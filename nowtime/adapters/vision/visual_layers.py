"""从当前可见的重复图标列提名图层开关。原始图和文字不跨帧保存。"""

import re

import numpy as np

from nowtime.adapters.vision import tool_grid, visual_text as labels, visual_regions as pixels
from nowtime.core.observation import DesktopError


def _eye(image, box):
    """寻找眼眶与中部笔画分离的轮廓，排除关闭、添加、复选框、锁和实心缩略图。"""
    l, t, r, b = box
    if not (2 <= l < r <= image.width-2 and 2 <= t < b <= image.height-2
            and 1 <= (r-l)/(b-t) <= 2.3 and 8 <= r-l <= 64):
        return False
    try:
        ink = pixels._ink(image, (l-2, t-2, r+2, b+2))[2:-2, 2:-2]
    except ValueError:
        return False
    h, w = ink.shape
    band = ink[h//3:h-h//3]
    if (band[:, w//3:w-w//3].mean() < .14 or ink.mean() >= .79
            or np.mean(ink != ink[:, ::-1]) >= .43):
        return False
    # 斜线可以穿过两个对角。三个以上角都有明显笔画或整行贯穿的方框不作显隐标志。
    dh, dw = max(2, h//5), max(2, w//5)
    corners = [side[:, :dw] for side in (ink[:dh], ink[-dh:])]
    corners += [side[:, -dw:] for side in (ink[:dh], ink[-dh:])]
    if sum(c.mean() > .4 for c in corners) >= 3 or np.count_nonzero(ink.all(axis=1)) >= 2:
        return False
    # 至少一条中部扫描线同时经过两侧眼眶与中间的瞳孔，须有间隙隔开。
    for line in band:
        if not (line[:w//4].any() and line[-(w//4):].any() and line[w//3:w-w//3].any()):
            continue
        if np.count_nonzero(np.diff(np.r_[False, line, False])) >= 6:
            return True
    return False


def hollow(image, box):
    """检查与相邻眼睛等大的空心轮廓。该外观只能帮助判断已隐藏，永远不授予点击。"""
    l, t, r, b = box
    if l < 1 or t < 1 or r >= image.width or b >= image.height or min(r-l,b-t) < 8:
        return False
    part = np.asarray(image.crop((l,t,r,b)), dtype=np.int16)
    h, w = part.shape[:2]
    mid = part[h//3:h-h//3, w//3:w-w//3]
    if np.ptp(mid, axis=(0,1)).max() > 20:
        return False
    stroke = np.max(np.abs(part-np.median(mid, axis=(0,1))), axis=2) >= 16
    return (.08 < stroke.mean() < .43 and stroke[:h//3].sum() >= w//2
            and stroke[-(h//3):].sum() >= w//2 and stroke[:, :w//3].sum() >= h//3
            and stroke[:, -(w//3):].sum() >= h//3)


def _aligned(box, others):
    """相邻行必须有大小相近、列中心对齐的同形开关。"""
    x, y = pixels.center(box)
    w, h = box[2]-box[0], box[3]-box[1]
    return any(abs(pixels.center(other)[0]-x) < .18*w
               and h < abs(pixels.center(other)[1]-y) <= min(100, max(4*h, 2.3*w))
               and .7*w <= other[2]-other[0] <= 1.3*w for other in others)


def _rows(image, eyes, grant):
    """覆盖图标两侧与整列，右侧开关和没有可见图标的同名行也参加复核。"""
    w, h = image.size
    l, r = min(b[0] for b in eyes), max(b[2] for b in eyes)
    rect = max(0, l-320), 0, min(w, r+320), h
    return labels.read(image, rect, grant)


def _matches(lines, name):
    """两轮识字遇到同名都必须明确停止，不能回到自由框选。"""
    found = [(box, score) for text, box, score in lines if text.casefold() == name.casefold()]
    if len(found) > 1:
        raise DesktopError("可见区域有多个同名图层，请先区分它们。")
    return found


def recovered(lines, local, name):
    """局部补读保留整列查重和名称证据。另一行的前缀不能推翻本行已有名称。"""
    matches = _matches(local, name)
    if matches:
        row = matches[0][0]
        for text, box, _ in lines:
            if labels.near(row, box) and box[0] < row[2] and box[2] > row[0]:
                if len(text) < 2 or not name.casefold().startswith(text.casefold()):
                    raise DesktopError("两次核对的图层名称不一致，没有点击。")
    return matches


def _columns(image):
    """逐列检查完整候选，不受工具栏放大图的数量上限影响。"""
    candidates = [b for b in tool_grid.isolated(image, max_aspect=2.3, strict=True) if _eye(image, b)]
    return [b for b in candidates if _aligned(b, candidates)]


def _switch(eyes, row):
    """同排多个相近的开关必须停止，不能把歧义交给自由框选。"""
    hits = [box for box in eyes if labels.near(box, row)
            and 0 <= max(row[0]-box[2], box[0]-row[2]) <= min(180, 6*(box[2]-box[0]))]
    if len(hits) > 1:
        raise DesktopError("同一图层旁有多个可能的开关，没有点击。")
    return hits[0] if hits else None


def consistent_column(image, row, box):
    """自由框选可能只覆盖一列，仍须回到当前帧检查其它列。"""
    switch = _switch(_columns(image), row)
    if switch is None:
        # 稀疏列表保留调用方对目标轮廓和相邻行的独立检查。
        return True
    x, y = pixels.center(box)
    return switch[0] <= x < switch[2] and switch[1] <= y < switch[3]


def proposal(image, goal, grant):
    """只允许同名唯一且与眼睛同排的图层。拒绝禁用、锁定和歧义。"""
    if (goal.kind != "layer" or goal.result not in ("visible", "hidden")
            or not grant.options.visual_explore or not grant.options.source.vision):
        return None
    grant.check(grant.frame)
    eyes = _columns(image)
    if not eyes:
        return None
    lines = _rows(image, eyes, grant)
    readings = [lines]
    grant.check(grant.frame)
    matches = _matches(lines, goal.target)
    if not matches:
        # 小字号的短后缀容易在整列中漏掉。按每个同前缀行的完整范围重读，
        # 不能仅补读第一处或把被截断的名称直接当作目标。
        short = [b for name, b, _ in lines if len(name) >= 2 and goal.target.casefold().startswith(name.casefold())]
        if not short or len(short) > 4:
            return None
        nearby = [b for b in eyes if any(labels.near(b, row)
                                         and 0 <= max(row[0]-b[2], b[0]-row[2]) < 155 for row in short)]
        if not nearby:
            return None
        l = min(b[0] for b in nearby+short)
        r = max(b[2] for b in nearby+short)
        h = max(row[3]-row[1] for row in short)
        top = min(row[1] for row in short)
        bottom = max(row[3] for row in short)
        roi = max(0,l-6), max(0,top-h), min(image.width,max(l+240,r+2*h)), min(image.height,bottom+3*h)
        local = labels.read(image, roi, grant)
        readings.append(local)
        grant.check(grant.frame)
        matches = recovered(lines, local, goal.target)
        # 补全名称不能消除首次读取的禁用、锁定提示。
        lines = [*lines, *local]
    if not matches or not .9 <= matches[0][1] <= 1:
        return None
    row = matches[0][0]
    if any(labels.near(row, b) and re.search(r"禁用|锁定|disabled|locked", text, re.I)
           for text, b, _ in lines):
        raise DesktopError("该图层可能已禁用或锁定，没有点击。")
    switch = _switch(eyes, row)
    target = None
    if not switch and goal.result == "hidden":
        # 至少两行的眼睛支持同一列，才允许按该列投影到目标行检查轮廓。
        options = []
        for box in eyes:
            l, t, r, b = box
            if not 0 <= max(row[0]-r, l-row[2]) <= 6*(r-l):
                continue
            y = pixels.center(row)[1]
            candidate = (l, y-(b-t)//2, r, y+(b-t+1)//2)
            if (hollow(image, candidate) and _aligned(candidate, eyes)
                    and not any(abs(l-old[0]) <= 2 for old in options)):
                options.append(candidate)
        if len(options) == 1:
            target = pixels.Target("layer", "goal", options[0], observation_only=True)
    if switch:
        target = pixels.Target("layer", "goal", switch)
    if target:
        for reading in readings:
            labels.require_coverage(reading, target)
    return target
