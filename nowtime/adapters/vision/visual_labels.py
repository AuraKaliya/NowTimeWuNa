"""只在本机检查视觉提案与可见标签是否冲突。识字不能生成操作或决定开关状态。"""

import re

import numpy as np

from nowtime.adapters.vision import visual_regions as pixels
from nowtime.adapters.vision import visual_text
from nowtime.adapters.vision.visual_text import UNSAFE as _UNSAFE, near as _near, gpu_ocr
from nowtime.adapters.vision.ocr.coverage import require_coverage
from nowtime.core.observation import DesktopError, contained


_MENU = {
    "file": ("文件", "file"), "edit": ("编辑", "edit"), "view": ("视图", "查看", "view"),
    "image": ("图像", "image"), "window": ("窗口", "window"), "tools": ("工具", "tools"),
    "help": ("帮助", "help"), "filter": ("滤镜", "filter", "filters"), "color": ("颜色", "color", "colors"),
}
_TAB = {
    "layers": ("图层", "layers"), "toolbar": ("工具栏", "toolbar"), "sidebar": ("侧边栏", "sidebar"),
    "panel": ("面板", "panel", "panels"), "tools": _MENU["tools"], "color": _MENU["color"], "view": _MENU["view"],
}
_PANEL = {
    "图层": _TAB["layers"], "属性": ("属性", "properties"), "工具": _TAB["tools"], "颜色": _TAB["color"],
    "历史": ("历史", "历史记录", "history"), "导航": ("导航", "导航器", "navigator"),
    "预览": ("预览", "preview"), "画笔": ("画笔", "brushes", "brush"), "时间轴": ("时间轴", "timeline"),
}
_ROLES = {"menu", "tab", "panel", "layer", "item", "toggle", "scroll_up", "scroll_down"}


def _region(image, target):
    """保留同栏和相邻行的上下文。识字框由局部原像素映射，绝不读其它窗口。"""
    l, t, r, b = target.box
    if not contained(target.box, (0, 0, *image.size)):
        raise DesktopError("视觉候选不在当前窗口内。")
    if target.role in ("item", "toggle"):
        return 0, 0, *image.size
    if target.role == "menu":
        if (t+b)//2 > min(120, image.height//6):
            raise DesktopError("无法核实为顶部菜单。")
        return max(0, l-300), 0, min(image.width, r+300), min(image.height, b+40)
    if target.role in ("panel", "tab"):
        return max(0, l-320), max(0, t-48), min(image.width, r+320), min(image.height, b+48)
    if target.role == "layer":
        # 同一列的可见范围均需查重，不将同名行截断在局部框外。
        return max(0, l-360), 0, min(image.width, r+360), image.height
    if target.role.startswith("scroll_"):
        return target.box
    return pixels.neighborhood(image.size, target.box, 72)


def _read(image, region, grant):
    """标签复核和提名共享同一只读分区策略。"""
    return visual_text.read(image, region, grant)


def _named(lines, target, goal, *, image=None, grant=None):
    """文字必须直接落在候选上。多菜单沿用同排旁证，孤立的文件菜单另验下拉标记。"""
    if target.role == "panel":
        names = _PANEL.get(goal.target, (goal.target.casefold(),))
        if _UNSAFE.search(goal.target):
            return False
    else:
        names = (_MENU if target.role == "menu" else _TAB).get(target.key, ())
    row = [(re.sub(r"\s*[（(]&?[a-z][)）]$", "", text.casefold()), box, score)
           for text, box, score in lines if _near(target.box, box)]
    if target.key == "peer" or target.role == "panel" and goal.target not in _PANEL:
        # 陌生标签只能由同一导航条上的两个独立邻居作旁证，不能用孤立命令充当面板。
        x, y = pixels.center(target.box)
        hits = [name for name, (a,b,c,d), score in row if a <= x < c and b <= y < d
                and score >= .9 and name.strip() and not _UNSAFE.search(name)]
        if len(hits) != 1 or target.role == "panel" and hits[0] not in names:
            return False
        names = hits
        aliases = _MENU if target.role == "menu" else {**_PANEL, **_TAB}
        neighbors = {name for name, (a,b,c,d), score in row if name not in names and score >= .9
                     and (c <= target.box[0] or a >= target.box[2])
                     and any(name in known for known in aliases.values())}
        if len(neighbors) < 2:
            return False
    if (target.role == "menu" and target.key == "file" and image is not None and grant is not None
            and not any(name in alternatives for name, _, _ in row
                        for key, alternatives in _MENU.items() if key != "file")):
        from nowtime.adapters.vision.menu_labels import single_file
        return single_file(image, row, target, goal, grant)
    x, y = pixels.center(target.box)
    matched = peer = 0
    for name, box, score in row:
        a, b, c, d = box
        if a <= x < c and b <= y < d:
            if (score < .9 or name not in names
                    or abs((a+c)//2-x) > max(4, (c-a)//4)):
                return False
            matched += 1
        elif name in names:
            return False
        elif score >= .9 and any(name in labels for labels in _MENU.values()):
            peer += 1
    return matched == 1 and (target.role != "menu" or peer >= 1)


def _layer(image, lines, target, goal):
    """仅核对唯一同名行与可见性图标列的关系，拒绝靠近另一行或文字上的候选。"""
    l, t, r, b = target.box
    w, h = r-l, b-t
    from nowtime.adapters.vision import visual_layers
    if target.observation_only:
        if goal.result != "hidden" or not visual_layers.hollow(image, target.box):
            return False
    elif w < h or w > 3*h or not visual_layers._eye(image, target.box):
        return False
    matches = [(box, score) for text, box, score in lines if text.casefold() == goal.target.casefold()]
    if len(matches) != 1:
        return False
    row, score = matches[0]
    if any(_near(row, box) and re.search(r"禁用|锁定|disabled|locked", name, re.I)
           for name, box, _ in lines):
        return False
    gap = max(row[0]-r, l-row[2])
    if not .9 <= score <= 1 or not _near(target.box, row) or not 0 <= gap <= min(144, 6*w):
        return False
    if not visual_layers.consistent_column(image, row, target.box):
        return False
    # 目标区域不能有文本覆盖，邻行也要存在同一列的图标轮廓。
    for text, box, _ in lines:
        if _near(target.box, box) and box[0] < r and box[2] > l:
            return False
    for _, box, quality in lines:
        y = pixels.center(box)[1]
        if (quality < .9 or abs(row[0]-box[0]) > max(w, 24)
                or not h < abs(y-(t+b)//2) <= max(80, 4*h)):
            continue
        patch = image.crop((l, max(0, y-h//2), r, min(image.height, y+h//2+1)))
        ink = np.asarray(patch, dtype=np.int16)
        if (np.count_nonzero(np.ptp(ink, axis=0).max(axis=1) >= 35) >= w * .55
                and np.count_nonzero(np.ptp(ink, axis=1).max(axis=1) >= 35) >= h * .5):
            return True
    return False


def _list(lines, target):
    """滚动区域内至少有三个对齐且分开的文本行。数值控件及危险命令不作列表导航。"""
    if any(_UNSAFE.search(text) or re.fullmatch(r"[+\d.,%°\- ]+", text) for text, _, _ in lines):
        return False
    x, y = pixels.center(target.box)
    rows = [box for _, box, score in lines if score >= .9]
    for anchor in rows:
        same = sorted((r for r in rows if abs(r[0] - anchor[0]) <= 12), key=lambda r: r[1])
        if (len(same) >= 3 and any(t <= y < b and l <= x < r for l,t,r,b in same)
                and sum(l <= x < r for l,_,r,_ in same) >= 3
                and all(a[3] <= b[1] for a, b in zip(same, same[1:]))):
            return True
    return False


def protection(image, names, grant, target):
    """具名保留对象必须在可核实的行内。仅在本轮比较图像，不将读数或名称存入经验。"""
    from nowtime.adapters.vision.visual_items import unique_row, state
    from hashlib import sha256

    lines = _read(image, (0, 0, *image.size), grant)
    result = []
    for name in names:
        box = unique_row(lines, name)
        if not box or _near(box, target.box):
            raise DesktopError("无法区分或核对需要保留的对象，已停止。")
        if target.role == "item" and state(image, box) != "inactive":
            raise DesktopError("切换选区可能改变需要保留的条目，未提交。")
        require_coverage(lines, pixels.Target("item", "goal", box))
        band = (0, box[1], image.width, box[3])
        result.append((box, sha256(image.crop(band).tobytes()).digest()))
    return tuple(result)


def check(image, target, goal, grant):
    """该接口没有执行权。结果只可否决既有候选，文字不出本机也不进入任务记忆。"""
    if target.role not in _ROLES:
        return
    grant.check(grant.frame)
    if not grant.options.visual_explore or not grant.options.source.vision:
        raise DesktopError("视觉探索权限已失效。")
    try:
        lines = _read(image, _region(image, target), grant)
        grant.check(grant.frame)
        require_coverage(lines, target)
        if target.role in ("item", "toggle"):
            from nowtime.adapters.vision import visual_items, visual_switches
            source = visual_items if target.role == "item" else visual_switches
            ok = source.check(image, target, goal, lines)
        elif target.role == "layer":
            ok = _layer(image, lines, target, goal)
            blocked = any(_near(target.box, box) and re.search(r"禁用|锁定|disabled|locked", name, re.I)
                          for name, box, _ in lines)
            if not ok and not blocked and not any(t.casefold() == goal.target.casefold() for t, _, _ in lines):
                # 小字号的末尾单笔字在整列识别时可能丢失。局部补读只允许修正同一行，
                # 其它行仍以全列查重，已有同名、低置信或错误行不能被替换。
                l, t, r, b = target.box
                near = max(0, l-8), max(0, t-40), min(image.width, r+220), min(image.height, b+80)
                local = _read(image, near, grant)
                grant.check(grant.frame)
                require_coverage(local, target)
                from nowtime.adapters.vision import visual_layers
                if visual_layers.recovered(lines, local, goal.target):
                    ok = _layer(image, local, target, goal)
        elif target.role.startswith("scroll_"):
            from nowtime.adapters.vision import list_view
            ok = (list_view.matches(image, target, lines) if list_view.has_track(image, target, lines)
                  else _list(lines, target))
        else:
            ok = _named(lines, target, goal, image=image, grant=grant)
        if ok:
            return
    except (OSError, ValueError, OverflowError):
        pass
    raise DesktopError("本机不能唯一核实目标标签和所在区域，已停止视觉探索。")
