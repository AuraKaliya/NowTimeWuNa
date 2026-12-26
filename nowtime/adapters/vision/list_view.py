"""用同列文本、滑槽和滑块提名可见列表及可行方向。不根据标题推断操作许可。"""

import re

import numpy as np

from nowtime.adapters.vision import visual_text as labels, visual_regions as pixels
from nowtime.core.observation import contained, intersects


_TOOL = re.compile(r"(?:工具|\s+tool)$", re.I)


def _runs(mask):
    """布尔投影转换为不重叠的半开区间。"""
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


def _track(image, bounds, rows):
    """查找文字右侧贯穿多行的两条独立边，核实中间只有一段高对比度滑块。"""
    _, top, right, bottom = bounds
    left = max(r for _, _, r, _ in rows[:3])
    first, third = (pixels.center(row)[1] for row in (rows[0], rows[2]))
    if not (top < first < third < bottom and left+8 < right):
        return None
    band = np.asarray(image.crop((left, first, right, third)), dtype=np.int16)
    # 只接受与相邻列形成明显反差、贯穿前三行的窄条，单根分隔线不算滚动槽。
    diff = np.abs(np.diff(band, axis=1)).max(axis=2)
    seams = [left+a+int(diff[:, a:b].mean(axis=0).argmax())+1
             for a, b in _runs((diff >= 9).mean(axis=0) >= .8)]
    if len(seams) < 2:
        return None
    x, end = seams[:2]
    width = end-x
    if not (3 <= width <= min(32, (third-first)//3) and left+2 <= x and end+2 <= right):
        return None
    strip = np.asarray(image.crop((x-2, top, end+2, bottom)), dtype=np.int16)
    middle = strip[:, 2+width//2]
    a, b = strip[:, 0], strip[:, -1]
    contrast = np.minimum(np.abs(middle-a).max(axis=1), np.abs(middle-b).max(axis=1))
    active = (contrast >= 12) & (np.abs(a-b).max(axis=1) < 20)
    span = next(((i, j) for i, j in _runs(active) if i < first-top and j > third-top), None)
    if not span:
        return None
    i, j = span
    if i == 0 or j == len(strip) or j-i < width*5:
        return None
    # 滑槽与滑块均须完整可见，按与两边面板的相对反差区分深浅主题。
    signal = contrast[i:j]
    low, high = np.percentile(signal, (7, 93))
    if high-low < 25 or np.minimum(abs(signal-low), abs(signal-high)).mean() > (high-low)*.16:
        return None
    handles = [(u, v) for u, v in _runs(signal > (low+high)/2) if v-u >= 2]
    if len(handles) != 1 or handles[0][1]-handles[0][0] < 2*width:
        return None
    remaining = {"scroll_down": len(signal)-handles[0][1], "scroll_up": handles[0][0]}
    directions = {key for key, space in remaining.items() if space >= max(width, 4)}
    return (x, top+i, end, top+j), directions


def _rows(lines, track):
    """要求滑槽旁只有一个对齐的文本列，没有重叠、危险标签、数值调节或弱识别。"""
    x, top, _, bottom = track
    if len(lines) < 3:
        return False
    boxes = [box for _, box, _ in lines]
    if any(not text or not .9 <= score <= 1 or labels.UNSAFE.search(text)
           or re.fullmatch(r"[+\d.,%°\- ]+", text) for text, _, score in lines):
        return False
    step = np.diff([pixels.center(box)[1] for box in boxes])
    return (all(abs(l-boxes[0][0]) <= 12 and top <= t < b <= bottom and l < r < x
                for l, t, r, b in boxes)
            and all(a[3] <= b[1] for a, b in zip(boxes, boxes[1:]))
            and step.max() <= 1.6*step.min() and boxes[0][1]-top <= step.min()
            and bottom-boxes[-1][3] <= step.min())


def has_track(image, target, lines) -> bool:
    """发现有效滑槽时必须按滑块位置复核，不能退回只看文字的滚动规则。"""
    if (target.role not in ("scroll_down", "scroll_up") or target.key != "list" or image.mode != "RGB"
            or len(lines) < 3 or not contained(target.box, (0, 0, *image.size))):
        return False
    boxes = sorted((box for _, box, _ in lines), key=lambda box: box[1])
    return bool(_track(image, target.box, boxes))


def matches(image, target, lines) -> bool:
    """用独立的局部识字结果复核四边及滚动方向；不允许用整个面板代替列表。"""
    if (target.role not in ("scroll_down", "scroll_up") or target.key != "list" or image.mode != "RGB"
            or len(lines) < 3
            or not contained(target.box, (0, 0, *image.size))):
        return False
    labels.require_coverage(lines, target)
    l, t, r, b = target.box
    if min(r-l, b-t) < 42 or (r-l)*(b-t) > image.width*image.height*.55:
        return False
    lines = sorted(lines, key=lambda item: item[1][1])
    boxes = [box for _, box, _ in lines]
    if any(not contained(box, target.box) for box in boxes):
        return False
    found = _track(image, target.box, boxes)
    if not found or target.role not in found[1] or not _rows(lines, found[0]):
        return False
    x, top, end, bottom = found[0]
    margin = max(6, boxes[0][3]-boxes[0][1])
    return bool(max(top-t, r-end, b-bottom, boxes[0][0]-l) <= margin
                and boxes[0][0] < pixels.center(target.box)[0] < x)


def _panels(image, lines):
    """每个对齐文字列从第一条可见行定位，不要求预设标题或标题存在。"""
    ordered = sorted((box for _, box, _ in lines), key=lambda b: (b[1], b[0]))
    known = set()
    for i, anchor in enumerate(ordered):
        l, t, _, b = anchor
        height = b-t
        if not 6 <= height <= 120:
            continue
        rows = [box for box in ordered[i:] if abs(box[0]-l) <= 12 and box[1]-t <= 7*height]
        if len(rows) < 3 or rows[1][1]-b > 2*height:
            continue
        bounds = l, max(0, t-2*height), min(image.width, l+26*height), image.height
        found = _track(image, bounds, rows)
        if not found or found[0] in known:
            continue
        track, directions = found
        x, top, end, bottom = track
        pad = max(3, (end-x)//2)
        area = (max(0, min(row[0] for row in rows[:3])-height//2), top-pad,
                min(image.width, end+pad), bottom+pad)
        if not contained(area, (0, 0, *image.size)):
            continue
        visible = sorted((item for item in lines if intersects(item[1], area)), key=lambda item: item[1][1])
        if any(not contained(box, area) for _, box, _ in visible) or not _rows(visible, track):
            continue
        known.add(track)
        yield area, directions, visible


def proposal(image, goal, grant, *, direction="auto") -> pixels.Target | None:
    """只在唯一、可核实的列表中导航。已决定方向时触边即停，不反向试探。"""
    if (goal.kind not in ("find", "item", "toggle") or image.mode != "RGB"
            or direction not in ("auto", "up", "down")
            or not grant.options.visual_explore or not grant.options.source.vision):
        return None
    name = goal.target.strip().casefold()
    if not name or labels.UNSAFE.search(name) or all(hi-lo < 25 for lo, hi in image.getextrema()):
        return None
    grant.check(grant.frame)
    lines = labels.read(image, (0, 0, *image.size), grant)
    grant.check(grant.frame)
    if not grant.options.visual_explore or not grant.options.source.vision:
        return None
    panels = list(_panels(image, lines))
    if len(panels) != 1:
        return None
    area, directions, visible = panels[0]
    def normalized(text):
        """保留名字原义，只有只读查找允许省略通用的工具后缀。"""
        text = text.strip().casefold()
        return (_TOOL.sub("", text) or text) if goal.kind == "find" else text
    seen = [item for item in lines if normalized(item[0]) == normalized(name)]
    if seen:
        if goal.kind == "find" and len(seen) == 1 and seen[0] in visible:
            target = pixels.Target("find", "goal", seen[0][1])
            labels.require_coverage(lines, target)
            return target
        return None
    for way in (("down", "up") if direction == "auto" else (direction,)):
        target = pixels.Target("scroll_"+way, "list", area)
        if target.role in directions and matches(image, target, visible):
            labels.require_coverage(lines, target)
            return target
    return None
