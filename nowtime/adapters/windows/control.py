"""在已获准的前台目标上按动作能力选路。任何写入之后都不再切换执行方式。"""

from nowtime.adapters.windows import background, controls, foreground as desktop
from nowtime.core.operations import CONTROLS, REVIEWED
from nowtime.core.observation import DesktopError, Reobserve


def _supports(node, name):
    """查询控件公开的能力。读取失败和未开放能力是不同结果。"""
    key = getattr(desktop._UI, "UIA_Is" + name + "PatternAvailablePropertyId")
    value = node.GetCurrentPropertyValueEx(key, True)
    if not isinstance(value, (bool, int)) or value not in (-1, 0, 1):
        raise DesktopError("暂时无法核实控件能力，请重新观察。")
    return bool(value)


def _directed(node, target, action):
    """选取与用户要求等效的控件操作，拒绝用系统输入绕过写入限制。"""
    kind = action["type"]
    if kind in REVIEWED or kind == "hover":
        return False
    if kind == "type":
        if not _supports(node, "Value"):
            return False
        provider = controls.pattern(node, "Value")
        if not provider or provider.CurrentIsReadOnly or provider.CurrentValue != "":
            raise DesktopError("输入框不是可写的空白字段，请核对已有内容。")
        return True
    if kind == "key":
        hwnd = controls.native(node)
        return bool(hwnd and desktop.gui.GetClassName(hwnd).casefold() == "edit"
                    and action["key"] in ("home", "end", "ctrl+a", "shift+home", "shift+end"))
    if kind in ("scroll", "hscroll"):
        return _supports(node, "Scroll")
    if kind in CONTROLS and kind not in ("set_checked", "select"):
        # 折叠、多选和数值设定没有通用的等价单击，交给控件自己的状态检查。
        return True
    if target.role == controls.TOGGLE:
        controls.verify_toggle(node, target)
        return _supports(node, "Toggle")
    if target.role in controls.SELECTION:
        return _supports(node, "SelectionItem")
    return target.role in controls.CLICKABLE and bool(target.name) and _supports(node, "Invoke")


def _target(api, snap, action, context):
    """在真实命中点复查身份与遮挡。坐标点击仅在唯一控件吻合时转成定向点击。"""
    target = desktop._control(snap, action) if "id" in action else None
    point = target.center if target else desktop._point(snap, action)
    desktop._guard(snap, point)
    if not target:
        desktop._compare_points(snap, [point])
        if action["type"] == "click":
            candidates = [(i, c) for i, c in enumerate(snap.controls, 1)
                          if c.role in controls.CLICKABLE and controls.inside(c.box, point)]
            if len(candidates) > 1:
                raise Reobserve("多个控件重叠，请重新定位。", reason="ambiguous_control")
            if candidates:
                index, target = candidates[0]
                action = {"type": "click", "id": index}
    node = desktop._check_hit(api, point, target, exact=True)
    controls.safe(node)
    if target:
        node = controls.find(api.ElementFromHandle(snap.hwnd), api, snap, target, context)
    return node, target, action


def _virtual(snap, action, context):
    """只在明确可定向时提交，返回是否采用定向方式及独立回读结果。"""
    if action["type"] == "key" and "id" not in action:
        return False, None
    if not desktop._actions.acquire(blocking=False):
        raise DesktopError("上一动作尚未结束。")
    try:
        with desktop._session() as api:
            node, target, local = _target(api, snap, action, context)
            if not target or not _directed(node, target, local):
                return False, None
            context.post("status", "正在使用虚拟键鼠…")
            desktop._guard(snap, target.center)
            return True, background._apply(snap, node, target, local, context, api=api)
    finally:
        desktop._actions.release()


def perform(snap, action, context, *, navigation):
    """确认规则在选路之前校验。回执不明、用户接管与未授权均不能触发补发。"""
    desktop.describe(snap, action)
    desktop._checkpoint(context)
    if navigation and not desktop.auto_allowed(snap, action):
        raise DesktopError("此步需单独确认。")
    if background.explorer_controls.explorer(snap):
        context.post("status", "正在操作文件视图…")
        return background.execute(snap, action, stop=context)
    used, verified = _virtual(snap, action, context)
    if used:
        return verified
    if context.submission != "未发出":
        raise DesktopError("本步可能已发出，请先核对结果。")
    kind = action["type"]
    if kind in CONTROLS:
        if kind != "set_checked":
            raise DesktopError("该控件未提供等效的操作方式。")
        target = desktop._control(snap, action)
        if target.checked == action["checked"]:
            return True
        action = {"type": "click", "id": action["id"]}
    context.post("status", "正在使用系统键鼠 · 动鼠标或按键可接管")
    desktop._checkpoint(context, 0.10)
    desktop.execute(snap, action, stop=context, require_focus=True, auto=navigation, controlled=True)
    return None
