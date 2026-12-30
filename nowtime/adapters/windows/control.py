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
    if kind in REVIEWED:
        return False
    if kind == "hover":
        return bool(controls.native(node))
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
                    and not desktop.gui.GetWindowLong(hwnd, background.wc.GWL_STYLE) & background.wc.ES_MULTILINE
                    and action["key"] in ("home", "end", "ctrl+a", "shift+home", "shift+end"))
    if kind in ("scroll", "hscroll"):
        if not _supports(node, "Scroll"):
            return False
        provider = controls.pattern(node, "Scroll")
        if not provider:
            raise DesktopError("无法复核滚动接口，请重新观察。")
        return provider.CurrentHorizontallyScrollable if kind == "hscroll" else provider.CurrentVerticallyScrollable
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


def _coordinates(api, snap, action, node, context, navigation):
    """只向命中位置已核对的滚动接口或同一画布发送定向操作。"""
    kind = action["type"]
    point = desktop._point(snap, action)
    if kind in ("scroll", "hscroll"):
        if navigation and node.CurrentControlType not in desktop._SCROLLABLE:
            raise DesktopError("当前位置不适合自动滚动，请手动操作。")
        targets = [item for item in snap.controls if controls.inside(item.box, point)]
        if any(t.blocked or not t.enabled or controls.HIGH_IMPACT.search(t.name) for t in targets):
            raise DesktopError("滚动位置有受限控件，请重新定位。")
        targets.sort(key=lambda t: (t.box[2] - t.box[0]) * (t.box[3] - t.box[1]))
        provider = background._scroll_provider(api, api.ElementFromHandle(snap.hwnd), snap, node, targets,
                                               context, horizontal=kind == "hscroll")
        if provider:
            context.post("status", "正在使用虚拟键鼠…")
            desktop._guard(snap, point)
            return True, background._scroll(snap, controls.native(node), provider, action, context)
    if kind == "drag" and node.CurrentControlType in background._SURFACE and not desktop.is_browser(snap):
        end = desktop._point(snap, action, "to_")
        desktop._guard(snap, end)
        recipient = controls.recipient(snap, point, context)
        if (controls.native(node) == recipient and controls.recipient(snap, end, context) == recipient
                and all(item.role in background._SURFACE or not controls.inside(item.box, point)
                        for item in snap.controls)):
            context.post("status", "正在使用虚拟键鼠…")
            return True, background._coordinates(snap, action, api, api.ElementFromHandle(snap.hwnd), context)
    return False, None


def _virtual(snap, action, context, navigation):
    """只在明确可定向时提交，返回是否采用定向方式及独立回读结果。"""
    if not desktop._actions.acquire(blocking=False):
        raise DesktopError("上一动作尚未结束。")
    try:
        with desktop._session() as api:
            if action["type"] == "key" and "id" not in action:
                if action["key"] not in ("home", "end", "ctrl+a", "shift+home", "shift+end"):
                    return False, None
                focused = desktop._focus(api, snap)
                identity = tuple(focused.GetRuntimeId())
                indices = [i for i, item in enumerate(snap.controls, 1)
                           if item.role == desktop._EDIT and item.runtime_id == identity]
                if len(indices) != 1:
                    return False, None
                action = dict(action, id=indices[0])
            node, target, local = _target(api, snap, action, context)
            if not target:
                return _coordinates(api, snap, local, node, context, navigation)
            if not _directed(node, target, local):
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
    used, verified = _virtual(snap, action, context, navigation)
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
