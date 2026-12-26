"""具名列表条目。只允许完整、唯一且有当前选区作旁证的普通文字行。"""

import re

import numpy as np

from nowtime.adapters.vision import visual_text as labels, visual_regions as pixels, visual_rows
from nowtime.adapters.vision.visual_rows import item_state as state
from nowtime.core.observation import DesktopError, contained, intersects


_BLOCKED = re.compile(r"禁用|锁定|不可用|只读|\b(disabled|locked|unavailable|read[ -]?only)\b", re.I)


def ordinary(text, quality):
    """拒绝数字调节、危险命令或残缺标签。名称不依赖应用和业务词典。"""
    return (bool(text.strip()) and .9 <= quality <= 1 and not labels.UNSAFE.search(text)
            and not _BLOCKED.search(text) and not re.fullmatch(r"[+\d.,%°\- ]+", text))


def unique_row(lines, name):
    """按完整名称在本次可见窗口查重。同排有禁用、危险或重叠字段时一律停止。"""
    found = [(box, score) for text, box, score in lines if text.strip().casefold() == name.casefold()]
    if len(found) > 1:
        raise DesktopError("当前窗口有多个同名条目，请先区分目标。")
    if not found:
        return None
    row, quality = found[0]
    if not ordinary(name, quality):
        raise DesktopError("条目名称或操作风险无法核实，未发送操作。")
    for text, box, score in lines:
        if box == row and text.strip().casefold() == name.casefold():
            continue
        if intersects(row, box) or labels.near(row, box) and not ordinary(text, score):
            raise DesktopError("目标行有重叠、禁用或危险文字，未发送操作。")
    return row


def _section(aligned, row):
    """先分隔大块空白与局部行距突增处。重叠行留给整组复核，不借分组跳过。"""
    boxes = [box for _, box, _ in aligned]
    here = boxes.index(row)
    gaps = np.diff([pixels.center(box)[1] for box in boxes])
    start = 0
    for i, (a, b) in enumerate(zip(boxes, boxes[1:])):
        space = b[1]-a[3]
        if space <= 0:
            continue
        # 两组的分界可以小于三个字高，但同时显著超过两侧的实际行距。
        nearby = [gaps[j] for j in (i-1, i+1)
                  if 0 <= j < len(gaps) and boxes[j][3] <= boxes[j+1][1]]
        height = (a[3]-a[1]+b[3]-b[1])/2
        if space > 3*height or nearby and gaps[i] > 1.5*max(nearby):
            if i >= here:
                return aligned[start:i+1]
            start = i+1
    return aligned[start:]


def neighbors(lines, row):
    """按同列字高分布及重复行距估计连续列表，不能以某个名称的字高决定其它行间距。"""
    l, t, _, b = row
    aligned = sorted((item for item in lines
                      if abs(item[1][0]-l) <= max(5, .5*max(b-t, item[1][3]-item[1][1]))),
                     key=lambda item: pixels.center(item[1])[1])
    group = _section(aligned, row)
    if any(not ordinary(text, score) for text, _, score in group):
        return []
    boxes = [box for _, box, _ in group]
    if len(boxes) < 2:
        return boxes
    heights = np.array([box[3]-box[1] for box in boxes])
    scale = np.median(heights)
    if (scale <= 0 or heights.min() < .65*scale or heights.max() > 1.5*scale
            or any(a[3] > b[1] or labels.near(a, b) for a, b in zip(boxes, boxes[1:]))):
        return []
    gaps = np.diff([pixels.center(box)[1] for box in boxes])
    # 稀疏排列需要多个相邻间距相互印证。单次跨空白不能成为另一行的旁证。
    if gaps.max() > 1.5*gaps.min() or (gaps.max() > 3*scale and
            (len(gaps) < 2 or np.max(abs(gaps-np.median(gaps))) > .5*scale)):
        return []
    return boxes


def _candidate(image, goal, lines):
    """要求同行位置不存在其它文字按钮，同一列表恰有一条可辨的选中底板。"""
    if goal.kind != "item" or goal.result != "selected":
        return None
    row = unique_row(lines, goal.target)
    if not row:
        return None
    column = neighbors(lines, row)
    if len(column) < 3 or any(not contained(b, (0, 0, *image.size)) for b in column):
        return None
    # 目标和同列邻行必须是普通单列文字，旁边的状态开关不能成为点击文字的依据。
    for box in column:
        for _, other, _ in lines:
            if (box != other and labels.near(box, other)
                    and max(box[0]-other[2], other[0]-box[2]) < 3*(box[3]-box[1])):
                return None
    entries = [visual_rows.item_evidence(image, box) for box in column]
    if not all(entries):
        return None
    modes = [mode for mode, _ in entries]
    if modes.count("selected") != 1:
        return None
    colors = np.array([color for mode, color in entries if mode == "inactive"])
    selected = entries[modes.index("selected")][1]
    if np.ptp(colors, axis=0).max() > 15 or np.abs(colors[0]-selected).max() < 25:
        return None
    return row


def proposal(image, goal, grant):
    """只在获准图像中为已点名的列表行给出文字中心。"""
    if (goal.kind != "item" or goal.result != "selected" or image.mode != "RGB"
            or not grant.options.visual_explore or not grant.options.source.vision):
        return None
    grant.check(grant.frame)
    lines = labels.read(image, (0, 0, *image.size), grant)
    grant.check(grant.frame)
    row = _candidate(image, goal, lines)
    if row:
        target = pixels.Target("item", "goal", row)
        labels.require_coverage(lines, target)
        return target
    return None


def check(image, target, goal, lines):
    """再次按当前整窗识字结果和选区检查原框，允许抗锯齿造成的轻微边界误差。"""
    if target.role != "item" or target.key != "goal" or target.end is not None:
        return False
    labels.require_coverage(lines, target)
    row = _candidate(image, goal, lines)
    return bool(row and all(abs(x-y) <= 2 for x, y in zip(row, target.box))
                and state(image, target.box) == state(image, row))
