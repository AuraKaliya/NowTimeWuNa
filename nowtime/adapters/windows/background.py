"""Session-scoped virtual pointer. No screen hit-testing, activation, clipboard or input injection.

The controller hands this worker a single, already authorized *window* snapshot.
Screen routes must be resolved into that window before calling execute(). Never
retry with physical input when an application does not expose a background path.
"""

from __future__ import annotations
from types import MappingProxyType

from nowtime.adapters.windows import controls as uia
import ctypes

import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.apps.explorer import controls as explorer_controls
from nowtime.adapters.windows import input_focus
from nowtime.core.observation import Takeover
from nowtime.core.operations import CONTROLS, FILES, REVIEWED

_SURFACE = d._CONTAINERS
_SCROLLABLE = _SURFACE | {50008, 50023, 50028, 50030, 50036}


def scope_error(snapshot):
    """使用协作浏览器自己的可见性诊断，其他窗口保留原始错误。"""
    from nowtime.adapters.apps.browser import controls as browser_controls

    return browser_controls.NOT_VISIBLE if browser_controls.is_browser(snapshot) else None


def point(snapshot: d.Snapshot, action: dict) -> tuple[int, int] | None:
    """Pure absolute location for the on-screen pointer marker (drag destination)."""
    d.describe(snapshot, action)
    if "id" in action:
        return d._control(snapshot, action).center
    if action["type"] == "key":
        return None
    return d._point(snapshot, action, "to_" if action["type"] == "drag" else "")


def _message(h, msg, wp, lp):
    # Only fixed message types and handles discovered from the live target.
    # No arbitrary commands, key sequences or unbounded waits.
    try:
        ok, result = gui.SendMessageTimeout(
            h, msg, wp, lp, wc.SMTO_BLOCK | wc.SMTO_ABORTIFHUNG | 0x20, 430
        )
    except Exception as exc:
        raise d.DesktopError("应用未及时响应后台操作，请检查当前状态。") from exc
    if not ok:
        raise d.DesktopError("应用拒绝后台操作，请检查当前状态。")
    return result


def _button(s, node, h, control, stop):
    # In the classic Windows provider, BM_CLICK (also some UIA Invoke/Toggle
    # implementations) activates the owner. Only use a *real child button's*
    # own BN_CLICKED notification with its live, verified ID and parent.
    parent = gui.GetParent(h)
    ident = gui.GetDlgCtrlID(h)
    style = gui.GetWindowLong(h, wc.GWL_STYLE) & 0xF
    if (
        not parent
        or not d.within(s.hwnd, parent)
        or not 1 <= ident <= 65535
        or gui.GetDlgItem(parent, ident) != h
        or not control.name
    ):
        raise d.DesktopError(uia.UNSUPPORTED)
    uia.guard(s, stop, parent)
    uia.safe(node)
    if uia.native(node) != h or d._clean(node.CurrentName) != control.name:
        raise d.DesktopError(uia.CHANGED)
    if control.role == uia.TOGGLE and style == wc.BS_AUTOCHECKBOX:
        expected = int(control.checked)
        if _message(h, wc.BM_GETCHECK, 0, 0) != expected:
            raise d.DesktopError(uia.CHANGED)
        uia.guard(s, stop, h)
        d.begin_input(stop)
        _message(h, wc.BM_SETCHECK, 1 - expected, 0)
        if _message(h, wc.BM_GETCHECK, 0, 0) != 1 - expected:
            raise d.DesktopError("应用未接受新的勾选状态。")
    elif control.role != uia.BUTTON or style not in (wc.BS_PUSHBUTTON, wc.BS_DEFPUSHBUTTON):
        raise d.DesktopError(uia.UNSUPPORTED)
    uia.guard(s, stop, h)
    if gui.GetParent(h) != parent or gui.GetDlgItem(parent, ident) != h:
        raise d.DesktopError(uia.CHANGED)
    d._checkpoint(stop)
    d.begin_input(stop)
    _message(parent, wc.WM_COMMAND, ident | (wc.BN_CLICKED << 16), h)


def _fill(s, node, h, cls, text, stop):
    """对原来的空框只写一次，用原提供者本机回读内容。"""
    value = uia.pattern(node, "Value")
    if not value or value.CurrentIsReadOnly:
        raise d.DesktopError("此编辑框未开放后台填写。")
    if value.CurrentValue != "":
        raise d.DesktopError("编辑框里已有内容，已暂停以免覆盖。")
    uia.safe(node)
    uia.guard(s, stop, h)
    if cls == "edit":
        if gui.GetWindowLong(h, wc.GWL_STYLE) & (wc.ES_PASSWORD | wc.ES_READONLY):
            raise d.DesktopError(uia.UNSUPPORTED)
        if _message(h, wc.WM_GETTEXTLENGTH, 0, 0) != 0:
            raise d.DesktopError(uia.CHANGED)
        data = ctypes.create_unicode_buffer(text)
        uia.guard(s, stop, h)
        d.begin_input(stop)
        if not _message(h, wc.WM_SETTEXT, 0, ctypes.addressof(data)):
            raise d.DesktopError("编辑框拒绝后台填写。")
    else:
        if value.CurrentValue != "":
            raise d.DesktopError(uia.CHANGED)
        uia.guard(s, stop, h)
        d.begin_input(stop)
        value.SetValue(text)
    return value


def _edit_selection(s, node, h, control, key, stop):
    """只读长度和选区，直接操作同一个标准单行编辑框，不发送按键或设置焦点。"""
    if not h or control.role != d._EDIT or key not in ("home", "end", "ctrl+a", "shift+home", "shift+end"):
        raise d.DesktopError("后台只能按编号在标准单行框内全选、定位或扩选到首尾。")

    def read():
        """EM_GETSEL 的两个返回分量各 16 位，保留全 1 的错误值。"""
        uia.guard(s, stop, h)
        uia.safe(node)
        if (uia.native(node) != h or tuple(node.GetRuntimeId()) != control.runtime_id
                or node.CurrentControlType != control.role or d._clean(node.CurrentName) != control.name
                or gui.GetClassName(h).casefold() != "edit"
                or gui.GetWindowLong(h, wc.GWL_STYLE) & (wc.ES_PASSWORD | wc.ES_MULTILINE | wc.ES_READONLY)):
            raise d.DesktopError("无法核实普通单行编辑框，已停止。")
        size = _message(h, wc.WM_GETTEXTLENGTH, 0, 0)
        pair = _message(h, wc.EM_GETSEL, 0, 0)
        start, end = pair & 0xFFFF, (pair >> 16) & 0xFFFF
        if not 0 <= start <= end <= size < 65535:
            raise d.DesktopError("无法核实编辑框的选区。")
        return size, (start, end)

    length, before = read()
    if key.startswith("shift+") and before[0] != before[1]:
        raise d.DesktopError("已有选区，无法确定从哪一端扩展选择。")
    # 首参数保留锚点。回读只能得到有序区间，不能据此还原先前选择的方向。
    args = {"home": (0, 0), "end": (length, length), "ctrl+a": (0, length),
            "shift+home": (before[0], 0), "shift+end": (before[0], length)}[key]
    wanted = tuple(sorted(args))
    if before != wanted:
        if read() != (length, before):
            raise d.DesktopError("编辑框内容长度或选区已改变，已保留现状。")
        uia.guard(s, stop, h)
        d.begin_input(stop)
        _message(h, wc.EM_SETSEL, *args)
    return True if read() == (length, wanted) else None


def _hover(s, h, control, stop, api):
    """仅在原控件的物理宿主内发送移动提示，不改变系统光标。"""
    target = uia.recipient(s, control.center, stop)
    if not h:
        # 无独立 HWND 的 UIA 节点必须在实际接收子树内，且前后两帧都没有叠放其它目标。
        current = d._scan(api, s.hwnd, s.rect, True)
        for controls in (s.controls, current):
            hits = [item for item in controls if uia.inside(item.box, control.center)]
            if (len(controls) >= 128 or any(item.blocked or not item.enabled or uia.HIGH_IMPACT.search(item.name)
                                            for item in hits)
                    or [item for item in hits if item.role not in _SURFACE or item == control] != [control]):
                raise d.DesktopError("悬停位置有遮挡或目标已改变。")
        host = api.ElementFromHandle(target)
        uia.safe(host)
        child = uia.find(host, api, s, control, stop, scope_error=scope_error)
        if uia.native(child):
            raise d.DesktopError(uia.CHANGED)
    elif h != target:
        raise d.DesktopError("无法核对悬停控件的接收窗口。")
    local = _packed(*gui.ScreenToClient(target, control.center))
    if uia.recipient(s, control.center, stop) != target:
        raise d.DesktopError(uia.CHANGED)
    d.begin_input(stop)
    _message(target, wc.WM_MOUSEMOVE, 0, local)


def _apply(s, node, control, a, stop, *, api=None):
    """优先使用目标应用接口，其次使用控件语义。调用失败后不补发点击。"""
    from nowtime.adapters.apps.browser import controls as browser_controls

    if browser_controls.is_browser(s):
        if a["type"] in ("scroll", "hscroll"):
            raise d.DesktopError("协作网页滚动需开启视觉并指定网页内位置。")
        return browser_controls.dispatch(s, node, control, a, stop)
    if explorer_controls.explorer(s):
        if a["type"] not in ("click", "select"):
            raise d.DesktopError("资源管理器后台操作仅支持选中项目。")
        explorer_controls.select(s, node, control, stop)
        return True
    if a["type"] in CONTROLS and a["type"] not in ("set_checked", "select"):
        return uia.set_state(s, node, control, a, stop)
    h = uia.native(node)
    if a["type"] == "key":
        return _edit_selection(s, node, h, control, a["key"], stop)
    if a["type"] in ("scroll", "hscroll"):
        # 纯控件路径的授权只涵盖该对象，不向其父级或其他 HWND 转发。
        return _scroll(s, h, uia.pattern(node, "Scroll"), a, stop)
    if a["type"] == "hover":
        _hover(s, h, control, stop, api)
        return
    cls = gui.GetClassName(h).casefold() if h else ""
    if a["type"] == "type":
        provider = _fill(s, node, h, cls, a["text"], stop)
        return uia.read_after(node, control, provider, a["text"])
    if control.role not in uia.CLICKABLE or not control.name:
        raise d.DesktopError(uia.UNSUPPORTED)
    if control.role == uia.TOGGLE:
        uia.verify_toggle(node, control)
        if a["type"] == "set_checked" and control.checked == a["checked"]:
            return True
    if cls == "button":
        _button(s, node, h, control, stop)
        return uia.read_after(node, control) if control.role == uia.TOGGLE else None
    pattern, method = (
        ("Toggle", "Toggle")
        if control.role == uia.TOGGLE
        else ("SelectionItem", "Select")
        if control.role in uia.SELECTION
        else ("Invoke", "Invoke")
    )
    provider = uia.pattern(node, pattern)
    if not provider:
        raise d.DesktopError(uia.UNSUPPORTED)
    uia.safe(node)
    if control.role == uia.TOGGLE:
        uia.verify_toggle(node, control)
    if control.role in uia.SELECTION and control.selected is not None:
        if bool(provider.CurrentIsSelected) != control.selected:
            raise d.DesktopError("选中状态已经改变，请重新观察。")
        if control.selected:
            if a["type"] == "select":
                return True
            raise d.DesktopError("该项目已选中，不需要再次点击。")
    uia.guard(s, stop, h)
    d.begin_input(stop)
    getattr(provider, method)()
    if control.role == uia.TOGGLE or control.role in uia.SELECTION:
        return uia.read_after(node, control, provider)


def _packed(x, y):
    if any(not -32768 <= n <= 32767 for n in (x, y)):
        raise d.DesktopError("此窗口的位置超出后台指针的坐标范围。")
    return (x & 65535) | ((y & 65535) << 16)


def _drag(s, h, start, end, controls, stop, *, check=None):
    from nowtime.application.actions.pointer import progress

    # A zero-length motion must never become an unchecked click on a canvas.
    if abs(end[0] - start[0]) <= max(4, d.win32api.GetSystemMetrics(wc.SM_CXDRAG)) and abs(
        end[1] - start[1]
    ) <= max(4, d.win32api.GetSystemMetrics(wc.SM_CYDRAG)):
        raise d.DesktopError("拖动距离过短，请明确指定起点和终点。")
    # Never cross controls or window boundaries, even within the same app.
    path = [
        (round(start[0] + (end[0] - start[0]) * i / 12), round(start[1] + (end[1] - start[1]) * i / 12))
        for i in range(13)
    ]
    for p in path:
        if uia.recipient(s, p, stop) != h or any(
            uia.inside(c.box, p)
            and (c.role not in _SURFACE or c.blocked or not c.enabled or uia.HIGH_IMPACT.search(c.name))
            for c in controls
        ):
            raise d.DesktopError("后台拖动只能在同一可用画布内完成。")
    last = _packed(*gui.ScreenToClient(h, start))
    pid = win32process.GetWindowThreadProcessId(h)[1]
    uia.guard(s, stop, h)
    pressed = False
    fraction = 0
    try:
        d.begin_input(stop)
        pressed = True
        _message(h, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, last)
        progress(0, True)
        for index, p in enumerate(path[1:], 1):
            d._checkpoint(stop, 0.012)
            if uia.recipient(s, p, stop) != h:
                raise d.DesktopError(uia.CHANGED)
            destination = _packed(*gui.ScreenToClient(h, p))
            d._checkpoint(stop)
            if check:
                check()
            _message(h, wc.WM_MOUSEMOVE, wc.MK_LBUTTON, destination)
            # 用户在下一段移动前接管时，抬起不能越过最后一次成功发送的位置。
            last = destination
            fraction = index / (len(path) - 1)
            progress(fraction, True)
    finally:
        if (
            pressed and gui.IsWindow(h)
            and d.within(s.hwnd, h)
            and win32process.GetWindowThreadProcessId(h)[1] == pid
        ):
            _message(h, wc.WM_LBUTTONUP, 0, last)
            progress(fraction, False)


def _scroll_provider(api, root, s, hit, targets, stop, *, horizontal=False):
    """优先在命中点内层容器选择支持目标方向的滚动接口。"""
    axis = "CurrentHorizontallyScrollable" if horizontal else "CurrentVerticallyScrollable"
    # A browser or presentation framework can expose multiple virtual
    # scrollers on a single HWND. Prefer the innermost visible container.
    candidates = [c for c in targets if c.role in _SCROLLABLE and c in s.controls]
    for c in candidates[:4]:
        node = uia.find(root, api, s, c, stop, scope_error=scope_error)
        pattern = uia.pattern(node, "Scroll")
        if pattern and getattr(pattern, axis):
            return pattern
    pattern = uia.pattern(hit, "Scroll")
    if pattern and getattr(pattern, axis):
        return pattern
    return None


def _scroll(s, h, provider, action, stop):
    """每次只滚动一个增量。只有原滚动容器逐步向指定方向移动才确认整步。"""
    horizontal = action["type"] == "hscroll"
    axis = "Horizontal" if horizontal else "Vertical"
    if not provider or not getattr(provider, "Current" + axis + "lyScrollable"):
        raise d.DesktopError("该控件没有开放这个方向的后台滚动。")
    steps = action["steps"]
    decreasing = (steps > 0) != horizontal
    amount = d._UI.ScrollAmount_SmallDecrement if decreasing else d._UI.ScrollAmount_SmallIncrement
    args = (amount, d._UI.ScrollAmount_NoAmount)
    position = "Current" + axis + "ScrollPercent"
    old = getattr(provider, position)
    for index in range(abs(steps)):
        uia.guard(s, stop, h)
        if not 0 <= old <= 100 or old == (0 if decreasing else 100):
            if index:
                return None
            raise d.DesktopError("本方向已到边界或无法读取滚动位置。")
        if getattr(provider, position) != old:
            raise d.DesktopError("滚动位置已经改变，已暂停。")
        d.begin_input(stop)
        provider.Scroll(*(args if horizontal else args[::-1]))
        new = getattr(provider, position)
        if not 0 <= new <= 100 or not (new < old if decreasing else new > old):
            return None
        if hasattr(stop, "progress_verified"):
            stop.progress_verified(index + 1, abs(steps))
        old = new
    return True


def _coordinates(s, a, api, root, stop):
    """将坐标约束在当前授权的客户区内，命中控件后与按编号使用相同的执行和回读。"""
    from nowtime.adapters.apps.browser import controls as browser_controls

    if a["type"] != "click" and browser_controls.is_browser(s):
        return browser_controls.surface(s, a, api, root, stop)
    if a["type"] != "click" and explorer_controls.explorer(s):
        raise d.DesktopError("此应用的后台滚动或拖动可能改变焦点，已暂停。")
    start = d._point(s, a)
    drag = a["type"] == "drag"
    end = d._point(s, a, "to_") if drag else start
    controls = d._scan(api, s.hwnd, s.rect, True)
    d._compare_points(s, [start, end] if drag else [start])
    h = uia.recipient(s, start, stop)
    hit = api.ElementFromHandle(h)
    if not explorer_controls.safe_view(s, hit):
        uia.safe(hit)
    targets = [c for c in controls if uia.inside(c.box, start)]
    if any(not c.enabled or c.blocked or uia.HIGH_IMPACT.search(c.name) for c in targets):
        raise d.DesktopError("目标位置含受限或不可用的控件。")
    targets.sort(key=lambda c: (c.box[2] - c.box[0]) * (c.box[3] - c.box[1]))
    if a["type"] == "click":
        control = uia.click_target(s, targets, start)
        # Also constrain virtual UIA controls to the actual client child at this point.
        node = uia.find(hit, api, s, control, stop, scope_error=scope_error)
        if uia.native(node) not in (0, h):
            raise d.DesktopError(uia.CHANGED)
        return _apply(s, node, control, a, stop)
    if drag:
        if hit.CurrentControlType not in _SURFACE or len(controls) >= 128:
            raise d.DesktopError(uia.UNSUPPORTED)
        _drag(s, h, start, end, controls, stop)
        return
    steps = a["steps"]
    horizontal = a["type"] == "hscroll"
    scroller = _scroll_provider(api, root, s, hit, targets, stop, horizontal=horizontal)
    if scroller:
        return _scroll(s, h, scroller, a, stop)
    # DefWindowProc 可能把滚动转发给父窗口，仅允许已核实的顶层授权。
    if d.foreground_root(s.hwnd) != s.hwnd:
        raise d.DesktopError("此子窗口不支持独立后台滚动。")
    if uia.recipient(s, start, stop) != h:
        raise d.DesktopError(uia.CHANGED)
    d.begin_input(stop)
    _message(h, 0x020E if horizontal else wc.WM_MOUSEWHEEL, ((steps * wc.WHEEL_DELTA) & 65535) << 16, _packed(*start))


def execute(snapshot: d.Snapshot, action: dict, stop=None) -> bool | None:
    """对当前授权执行一步。仅在可直接回读时返回 True，其余交由新观察核实。"""
    d._checkpoint(stop)
    if not isinstance(action, (dict, MappingProxyType)):
        raise d.DesktopError("无效操作。")
    a = action.copy()
    s = snapshot
    d.describe(s, a)
    if a["type"] in FILES:
        raise d.DesktopError("请通过资源管理器任务执行文件操作。")
    if a["type"] in REVIEWED:
        raise d.DesktopError("此手势需切换到逐步确认。")
    if a["type"] == "key" and "id" not in a:
        raise d.DesktopError("后台操作不发送全局按键。请使用控件编号或滚动。")
    if not d._actions.acquire(blocking=False):
        raise d.DesktopError("上一动作尚未结束。")
    try:
        with explorer_controls.apartment(s), d._session() as api:
            uia.guard(s, stop)
            root = api.ElementFromHandle(s.hwnd)
            if not explorer_controls.safe_view(s, root):
                uia.safe(root)
            root_window = d.foreground_root(s.hwnd)
            before = input_focus.require_background(root_window)
            if a["type"] == "key" and not before.keyboard:
                raise Takeover("键盘焦点暂时无法确认，未调整选区。")
            try:
                if "id" in a:
                    control = d._control(s, a)
                    node = uia.find(root, api, s, control, stop, scope_error=scope_error)
                    return _apply(s, node, control, a, stop, api=api)
                return _coordinates(s, a, api, root, stop)
            finally:
                # 命中失败或提供者报错也可能伴随用户接管。接管优先于重新定位。
                input_focus.verify(before, input_focus.current(), root_window)
    finally:
        # 所属网页线程若仍在执行，不能提前释放整个进程的输入许可。
        try:
            if hasattr(stop, "drain"):
                stop.drain()
        finally:
            d._actions.release()
