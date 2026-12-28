"""菜单定位和独立复核共用的文字、箭头和省略号判断。"""

import re

import numpy as np

from nowtime.adapters.vision import visual_text, visual_geometry as pixels
from nowtime.core.observation import contained, intersects


FILE = re.compile(r"(文件|file)\s*[νv⌄∨˅▼▾]?", re.I)


def requested(goal):
    """只匹配明确查找普通导出入口的原话，不支持快速导出或带参数的操作。"""
    return bool(goal.kind == "find" and goal.result == "located"
                and re.fullmatch(r"导出(?:入口|选项|功能|菜单|按钮)?|export", goal.target, re.I))


def _arrow(mask):
    """小箭头需要两端向下收拢，不能把相邻文字、横线或朝上的尖角当作下拉标志。"""
    h, w = mask.shape
    if h < 3 or w < 5 or not .8 <= w/h <= 2.8 or not mask.any(axis=1).all():
        return False
    upper = np.flatnonzero(mask[:max(1, h//3)].any(axis=0))
    lower = np.flatnonzero(mask[2*h//3:].any(axis=0))
    return (upper[0] <= w*.2 and upper[-1] >= w*.75
            and lower[0] > upper[0] and lower[-1] < upper[-1]
            and abs(lower.mean()-(w-1)/2) < w*.2 and lower[-1]-lower[0] <= w*.6)


def parts_for_label(image, box, *, menu):
    """按当前文字高度分离右侧箭头或省略号。识字漏掉末尾符号时，至多向右多看一个字。"""
    l, t, r, b = box
    h = b-t
    if not 8 <= h <= 120 or not contained(box, (0, 0, *image.size)):
        return None
    x = max(0, l-h//6)
    for margin in (h//10, h):
        patch = np.asarray(image.crop((x, t, min(image.width, r+margin), b)), dtype=np.int16)
        diff = np.abs(patch-np.median(patch, axis=(0, 1))).max(axis=2)
        ink = diff >= max(36, diff.max()*.35)
        edges = np.flatnonzero(np.diff(np.r_[False, ink.any(axis=0), False])).reshape(-1, 2)
        count = 1 if menu else 3
        if len(edges) <= count or edges[0, 0] == 0 or edges[-1, 1] == ink.shape[1]:
            continue
        split = edges[-count, 0]
        rows, cols = np.nonzero(ink[:, :split])
        a, y, c, z = int(cols.min()), int(rows.min()), int(cols.max()+1), int(rows.max()+1)
        height = z-y
        if not (h*.42 <= height <= h and 1.2 <= (c-a)/height <= 3.6 and 1 < split-c <= height):
            continue
        tail = ink[:, split:]
        rows, cols = np.nonzero(tail)
        top, bottom, width = int(rows.min()), int(rows.max())+1, int(cols.max())+1
        if menu:
            if (not .3*height <= width <= height or bottom-top > height*.7
                    or abs((top+bottom)-(y+z)) > height*.65
                    or not _arrow(tail[top:bottom, :width])):
                continue
        else:
            # 分别核实三枚等距小点，排除“立即导出”、普通按钮和另一段文字。
            dots = edges[-3:]
            steps = np.diff(dots[:, 0])
            if (bottom-top > max(3, height*.28) or np.diff(dots, axis=1).max() > max(3, height*.28)
                    or steps.max() > steps.min()*1.65 or not .4*height <= width <= height*1.6):
                continue
        return (x+a, t+y, x+c, t+z), x+int(split)
    return None


def single_file(image, lines, target, goal, grant):
    """没有其它标准菜单作旁证时，额外核实下拉箭头和不含箭头的独立标签。"""
    if not requested(goal) or target.key != "file":
        return False
    files = [(text, box, score) for text, box, score in lines if FILE.fullmatch(text)]
    if len(files) != 1:
        return False
    text, box, score = files[0]
    if score < .75 or sum(intersects(other, box) for _, other, _ in lines) != 1:
        return False
    parts = parts_for_label(image, box, menu=True)
    if not parts:
        return False
    label, arrow = parts
    l, t, r, b = label
    x, y = pixels.center(target.box)
    if not (l <= x < r and t <= y < b and abs(x-(l+r)//2) <= (r-l)/3):
        return False
    pad = max(2, (b-t)//3)
    region = max(0, l-pad), max(0, t-pad), min(arrow-1, r+pad), min(image.height, b+pad)
    clean = visual_text.read(image, region, grant)
    grant.check(grant.frame)
    visual_text.require_coverage(clean, target)
    return (len(clean) == 1 and clean[0][2] >= .9
            and clean[0][0].casefold() == FILE.fullmatch(text)[1].casefold()
            and visual_text.near(label, clean[0][1]) and intersects(label, clean[0][1]))
