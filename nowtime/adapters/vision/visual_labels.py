"""只在本机检查视觉提案与可见标签是否冲突。识字不能生成操作或决定开关状态。"""

import re
from time import monotonic

import numpy as np

from nowtime.adapters.vision import visual_regions as pixels
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.core.observation import DesktopError, Frame, contained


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
_UNSAFE = re.compile(
    r"删除|清空|授权|付款|支付|购买|执行|运行|发送|提交|保存|导出|确认|重置|覆盖|移除|安装|"
    r"密码|验证码|登录|上传|下载|分享|退出|注销|脚本|命令|转账|同意|审批|发布|充值|订阅|"
    r"\b(delete|remove|clear|reset|confirm|approve|allow|save|export|submit|pay|buy|send|transfer|sign in|"
    r"login|password|publish|download|upload|install|run|execute|quit|overwrite|share|accept|subscribe)\b", re.I)
_ROLES = {"menu", "tab", "panel", "layer", "scroll_up", "scroll_down"}


def _region(image, target):
    """保留同栏和相邻行的上下文。识字框由局部原像素映射，绝不读其它窗口。"""
    l, t, r, b = target.box
    if not contained(target.box, (0, 0, *image.size)):
        raise DesktopError("视觉候选不在当前窗口内。")
    if target.role == "menu":
        if (t+b)//2 > min(120, image.height//6):
            raise DesktopError("无法核实为顶部菜单。")
        return max(0, l-300), 0, min(image.width, r+300), min(image.height, b+40)
    if target.role == "layer":
        # 同一列的可见范围均需查重，不将同名行截断在局部框外。
        return max(0, l-360), 0, min(image.width, r+360), image.height
    if target.role.startswith("scroll_"):
        return target.box
    return pixels.neighborhood(image.size, target.box, 72)


def _read(image, region, grant):
    """受限等待本机识字。识别不出文字、用户接管或子进程异常时不能继续。"""
    if not gpu_ocr.available():
        raise DesktopError("核实此类入口需要本机 GPU 识字组件，未执行操作。")
    encoded = pixels.jpeg(image, region, limit=1600)
    frame = Frame(1, monotonic(), True, encoded, "", None, region)
    worker = gpu_ocr.Worker()
    try:
        grant.check(grant.frame)
        worker.submit(frame)
        until = monotonic() + 10
        while monotonic() < until and not worker.failed:
            grant.check(grant.frame)
            lines = worker.latest(frame)
            if lines:
                if len(lines) >= 96:
                    raise DesktopError("局部文字过多，无法排除重复目标。")
                return [(line.text.strip(), pixels.mapped(region, list(line.box)), line.score) for line in lines]
            if grant.wait(.05):
                raise DesktopError("视觉探索已停止。")
        raise DesktopError("未能在本机核实标签，请先核对目标。")
    finally:
        worker.close()
        if not worker.wait_closed():
            raise DesktopError("本机识字尚未退出，已停止探索。")


def _near(box, other):
    """要求文字与候选的垂直中心落在同一行，不按最短距离猜测。"""
    return abs(pixels.center(box)[1] - pixels.center(other)[1]) <= max(4, (other[3]-other[1])*.36)


def _named(lines, target, goal, *, image=None, grant=None):
    """文字必须直接落在候选上。多菜单沿用同排旁证，孤立的文件菜单另验下拉标记。"""
    if target.role == "panel":
        names = _PANEL.get(goal.target, ())
    else:
        names = (_MENU if target.role == "menu" else _TAB).get(target.key, ())
    row = [(re.sub(r"\s*[（(]&?[a-z][)）]$", "", text.casefold()), box, score)
           for text, box, score in lines if _near(target.box, box)]
    if (target.role == "menu" and target.key == "file" and image is not None and grant is not None
            and not any(name in alternatives for name, _, _ in row
                        for key, alternatives in _MENU.items() if key != "file")):
        from nowtime.adapters.vision import menu_view
        return menu_view.single_file(image, row, target, goal, grant)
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
        if target.role == "layer":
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
                from nowtime.adapters.vision import visual_layers
                if visual_layers.recovered(lines, local, goal.target):
                    ok = _layer(image, local, target, goal)
        elif target.role.startswith("scroll_"):
            from nowtime.adapters.vision import list_view
            ok = _list(lines, target) or list_view.matches(image, target, lines)
        else:
            ok = _named(lines, target, goal, image=image, grant=grant)
        if ok:
            return
    except (OSError, ValueError, OverflowError):
        pass
    raise DesktopError("本机不能唯一核实目标标签和所在区域，已停止视觉探索。")
