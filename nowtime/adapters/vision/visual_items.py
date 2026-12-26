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


def neighbors(lines, row):
    """由可见同列行的高度、间隔及对齐关系确定连续范围，不跨过大块空白。"""
    l, t, _, b = row
    h = b-t
    y = pixels.center(row)[1]
    aligned = sorted((item for item in lines if abs(item[1][0]-l) <= max(5, .5*h)),
                     key=lambda item: pixels.center(item[1])[1])
    here = next(i for i, item in enumerate(aligned) if item[1] == row)
    start = end = here
    for step in (-1, 1):
        i, last = here, y
        while 0 <= i+step < len(aligned):
            i += step
            text, box, score = aligned[i]
            current = pixels.center(box)[1]
            gap = abs(current-last)
            if gap > 3*h:
                break
            if (not ordinary(text, score) or gap < h or not .65*h <= box[3]-box[1] <= 1.5*h
                    or labels.near(row, box) or intersects(row, box)):
                return []
            last = current
            start, end = min(start, i), max(end, i)
    return [box for _, box, _ in aligned[start:end+1]]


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
    heights = np.diff([pixels.center(b)[1] for b in column])
    if heights.max() > heights.min()*1.5:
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
