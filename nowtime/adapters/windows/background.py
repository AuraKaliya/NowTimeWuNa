"""Session-scoped virtual pointer. No screen hit-testing, activation, clipboard or input injection.

The controller hands this worker a single, already authorized *window* snapshot.
Screen routes must be resolved into that window before calling execute(). Never
retry with physical input when an application does not expose a background path.
"""

from __future__ import annotations

import ctypes
import re
from array import array

import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.apps.explorer import controls as explorer_controls
from nowtime.adapters.windows import input_focus

_BUTTON = 50000
_TOGGLE = 50002
_SELECTION = {50007, 50013, 50019, 50024, 50029}
_CLICKABLE = _SELECTION | {_BUTTON, _TOGGLE, 50005, 50011, 50031}
_SURFACE = d._CONTAINERS
_SCROLLABLE = _SURFACE | {50008, 50023, 50028, 50030, 50036}
_HIGH_IMPACT = re.compile(
    r"同意|批准|信任|允许|确认|授权|注销|上传|分享|转发|回复|传送|发出|清除|重置|永久|移除|订阅|"
    r"^(?:是|确定|yes|ok)\s*(?:\(&.\))?$|\b(confirm|reply|forward|allow|subscribe)\b|"
    r"\b(approve|accept|trust|post|upload|share|clear|reset|log out|sign out|unsubscribe)\b",
    re.I,
)
_UNSUPPORTED = "这里不支持后台操作。可切换到逐步确认模式，或手动完成。"
_CHANGED = "目标控件或窗口已改变，已暂停后台操作。"


def point(snapshot: d.Snapshot, action: dict) -> tuple[int, int] | None:
    """Pure absolute location for the on-screen pointer marker (drag destination)."""
    d.describe(snapshot, action)
    if "id" in action:
        return d._control(snapshot, action).center
    if action["type"] == "key":
        return None
    return d._point(snapshot, action, "to_" if action["type"] == "drag" else "")


def _inside(rect, pos):
    x, y = pos
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def _native(node):
    return int(node.CurrentNativeWindowHandle or 0) & 0xFFFFFFFF


def _guard(s, stop, h=None):
    d._checkpoint(stop)
    if d._target(s.hwnd) != (s.pid, s.title) or d._rect(s.hwnd) != s.rect:
        raise d.DesktopError(_CHANGED)
    if h and h != s.hwnd:
        if not (d.within(s.hwnd, h) and gui.IsWindowVisible(h) and gui.IsWindowEnabled(h)):
            raise d.DesktopError(_CHANGED)
        d._verify_component(s, h)
    input_focus.require_background(d.foreground_root(s.hwnd))
    d._checkpoint(stop)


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


def _pattern(node, name):
    try:
        unknown = node.GetCurrentPattern(getattr(d._UI, "UIA_" + name + "PatternId"))
        if unknown:
            return unknown.QueryInterface(getattr(d._UI, "IUIAutomation" + name + "Pattern"))
    except (OSError, ValueError, d.comtypes.COMError):
        pass
    return None


def _safe(node):
    d._check_node(node)
    if node.CurrentIsOffscreen or _HIGH_IMPACT.search(node.CurrentName or ""):
        raise d.DesktopError("目标不可见或涉及敏感操作，请手动完成。")


def _find(root, api, s, control, stop, *, file_view=False):
    """Use an opaque RuntimeId within the selected subtree, not a scan array index."""
    if not control.enabled or (control.blocked and not file_view) or not control.runtime_id:
        raise d.DesktopError(_CHANGED)
    cond = api.CreatePropertyCondition(d._UI.UIA_RuntimeIdPropertyId, array("i", control.runtime_id))
    node = root.FindFirst(d._UI.TreeScope_Subtree, cond)
    if not node:
        raise d.DesktopError(_CHANGED)
    if file_view:
        if not node.CurrentIsEnabled or node.CurrentIsOffscreen or node.CurrentIsPassword:
            raise d.DesktopError(_CHANGED)
    else:
        _safe(node)
    rect = node.CurrentBoundingRectangle
    x, y, r, b = s.rect
    bounds = max(x, rect.left), max(y, rect.top), min(r, rect.right), min(b, rect.bottom)
    if (
        tuple(node.GetRuntimeId()) != control.runtime_id
        or node.CurrentControlType != control.role
        or d._clean(node.CurrentName) != control.name
        or bounds != control.box
    ):
        raise d.DesktopError(_CHANGED)
    h = _native(node)
    try:
        d._verify_focus_scope(api, s, node)
    except d.DesktopError:
        from nowtime.adapters.apps.browser import controls as browser_controls

        if browser_controls.is_browser(s):
            raise d.DesktopError(browser_controls.NOT_VISIBLE) from None
        raise
    if file_view:
        # 文件接口只核对对象，不向前台应用或输入队列发送鼠标消息。
        d._checkpoint(stop)
    else:
        _guard(s, stop, h)
    return node


def _verify_toggle(node, control):
    if control.checked is None:
        raise d.DesktopError("无法确认原有勾选状态，已暂停。")
    value = node.GetCurrentPropertyValueEx(d._UI.UIA_ToggleToggleStatePropertyId, True)
    if type(value) is not int or value != int(control.checked):
        raise d.DesktopError("勾选状态已改变，请重新观察。")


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
        raise d.DesktopError(_UNSUPPORTED)
    _guard(s, stop, parent)
    _safe(node)
    if _native(node) != h or d._clean(node.CurrentName) != control.name:
        raise d.DesktopError(_CHANGED)
    if control.role == _TOGGLE and style == wc.BS_AUTOCHECKBOX:
        expected = int(control.checked)
        if _message(h, wc.BM_GETCHECK, 0, 0) != expected:
            raise d.DesktopError(_CHANGED)
        _guard(s, stop, h)
        _message(h, wc.BM_SETCHECK, 1 - expected, 0)
        if _message(h, wc.BM_GETCHECK, 0, 0) != 1 - expected:
            raise d.DesktopError("应用未接受新的勾选状态。")
    elif control.role != _BUTTON or style not in (wc.BS_PUSHBUTTON, wc.BS_DEFPUSHBUTTON):
        raise d.DesktopError(_UNSUPPORTED)
    _guard(s, stop, h)
    if gui.GetParent(h) != parent or gui.GetDlgItem(parent, ident) != h:
        raise d.DesktopError(_CHANGED)
    d._checkpoint(stop)
    _message(parent, wc.WM_COMMAND, ident | (wc.BN_CLICKED << 16), h)


def _fill(s, node, h, cls, text, stop):
    value = _pattern(node, "Value")
    if not value or value.CurrentIsReadOnly:
        raise d.DesktopError("此编辑框未开放后台填写。")
    if value.CurrentValue != "":
        raise d.DesktopError("编辑框里已有内容，已暂停以免覆盖。")
    _safe(node)
    _guard(s, stop, h)
    if cls == "edit":
        if gui.GetWindowLong(h, wc.GWL_STYLE) & (wc.ES_PASSWORD | wc.ES_READONLY):
            raise d.DesktopError(_UNSUPPORTED)
        if _message(h, wc.WM_GETTEXTLENGTH, 0, 0) != 0:
            raise d.DesktopError(_CHANGED)
        data = ctypes.create_unicode_buffer(text)
        d._checkpoint(stop)
        if not _message(h, wc.WM_SETTEXT, 0, ctypes.addressof(data)):
            raise d.DesktopError("编辑框拒绝后台填写。")
    else:
        if value.CurrentValue != "":
            raise d.DesktopError(_CHANGED)
        d._checkpoint(stop)
        value.SetValue(text)


def _apply(s, node, control, a, stop):
    from nowtime.adapters.apps.browser import controls as browser_controls

    if browser_controls.dispatch(s, node, control, a, stop):
        return
    if explorer_controls.explorer(s):
        if a["type"] != "click":
            raise d.DesktopError("资源管理器后台操作仅支持选中项目。")
        explorer_controls.select(s, node, control, stop)
        return
    h = _native(node)
    cls = gui.GetClassName(h).casefold() if h else ""
    if a["type"] == "type":
        _fill(s, node, h, cls, a["text"], stop)
        return
    if control.role not in _CLICKABLE or not control.name:
        raise d.DesktopError(_UNSUPPORTED)
    if control.role == _TOGGLE:
        _verify_toggle(node, control)
    if cls == "button":
        _button(s, node, h, control, stop)
        return
    pattern, method = (
        ("Toggle", "Toggle")
        if control.role == _TOGGLE
        else ("SelectionItem", "Select")
        if control.role in _SELECTION
        else ("Invoke", "Invoke")
    )
    provider = _pattern(node, pattern)
    if not provider:
        raise d.DesktopError(_UNSUPPORTED)
    _safe(node)
    if control.role == _TOGGLE:
        _verify_toggle(node, control)
    if control.role in _SELECTION and control.selected is not None:
        if bool(provider.CurrentIsSelected) != control.selected:
            raise d.DesktopError("选中状态已经改变，请重新观察。")
        if control.selected:
            raise d.DesktopError("该项目已选中，不需要再次点击。")
    _guard(s, stop, h)
    getattr(provider, method)()


def _recipient(s, pos, stop):
    """Walk client-local Z order, independently of unrelated covering apps."""
    h = s.hwnd
    for _ in range(32):
        local = gui.ScreenToClient(h, pos)
        if not _inside(gui.GetClientRect(h), local):
            raise d.DesktopError(_CHANGED)
        child = gui.ChildWindowFromPointEx(h, local, wc.CWP_SKIPINVISIBLE)
        if not child:
            raise d.DesktopError(_CHANGED)
        if child == h:
            _guard(s, stop, h)
            return h
        if not gui.IsWindowEnabled(child) or not d.within(s.hwnd, child):
            raise d.DesktopError(_CHANGED)
        h = child
    raise d.DesktopError(_UNSUPPORTED)


def _packed(x, y):
    if any(not -32768 <= n <= 32767 for n in (x, y)):
        raise d.DesktopError("此窗口的位置超出后台指针的坐标范围。")
    return (x & 65535) | ((y & 65535) << 16)


def _drag(s, h, start, end, controls, stop):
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
        if _recipient(s, p, stop) != h or any(
            _inside(c.box, p)
            and (c.role not in _SURFACE or c.blocked or not c.enabled or _HIGH_IMPACT.search(c.name))
            for c in controls
        ):
            raise d.DesktopError("后台拖动只能在同一可用画布内完成。")
    last = _packed(*gui.ScreenToClient(h, start))
    pid = win32process.GetWindowThreadProcessId(h)[1]
    _guard(s, stop, h)
    try:
        _message(h, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, last)
        progress(0, True)
        for index, p in enumerate(path[1:], 1):
            d._checkpoint(stop, 0.012)
            if _recipient(s, p, stop) != h:
                raise d.DesktopError(_CHANGED)
            last = _packed(*gui.ScreenToClient(h, p))
            d._checkpoint(stop)
            _message(h, wc.WM_MOUSEMOVE, wc.MK_LBUTTON, last)
            progress(index / (len(path) - 1), True)
    finally:
        if (
            gui.IsWindow(h)
            and d.within(s.hwnd, h)
            and win32process.GetWindowThreadProcessId(h)[1] == pid
        ):
            _message(h, wc.WM_LBUTTONUP, 0, last)


def _scroll_provider(api, root, s, hit, targets, stop):
    # A browser or presentation framework can expose multiple virtual
    # scrollers on a single HWND. Prefer the innermost visible container.
    candidates = [c for c in targets if c.role in _SCROLLABLE and c in s.controls]
    for c in candidates[:4]:
        node = _find(root, api, s, c, stop)
        pattern = _pattern(node, "Scroll")
        if pattern and pattern.CurrentVerticallyScrollable:
            return pattern
    pattern = _pattern(hit, "Scroll")
    if pattern and pattern.CurrentVerticallyScrollable:
        return pattern
    return None


def _coordinates(s, a, api, root, stop):
    from nowtime.adapters.apps.browser import controls as browser_controls

    if a["type"] != "click" and (browser_controls.is_browser(s) or explorer_controls.explorer(s)):
        raise d.DesktopError("此应用的后台滚动或拖动可能改变焦点，已暂停。")
    start = d._point(s, a)
    drag = a["type"] == "drag"
    end = d._point(s, a, "to_") if drag else start
    controls = d._scan(api, s.hwnd, s.rect, True)
    d._compare_points(s, [start, end] if drag else [start])
    h = _recipient(s, start, stop)
    hit = api.ElementFromHandle(h)
    if not explorer_controls.safe_view(s, hit):
        _safe(hit)
    targets = [c for c in controls if _inside(c.box, start)]
    if any(not c.enabled or c.blocked or _HIGH_IMPACT.search(c.name) for c in targets):
        raise d.DesktopError("目标位置含受限或不可用的控件。")
    targets.sort(key=lambda c: (c.box[2] - c.box[0]) * (c.box[3] - c.box[1]))
    if a["type"] == "click":
        # Verify a coordinate as a real, named control. Do not blindly click
        # a custom-drawn surface or select a different control after repaint.
        candidates = [n for n in targets if n.role in _CLICKABLE]
        if len(candidates) != 1 or candidates[0] not in s.controls:
            raise d.DesktopError("无法核实坐标下的控件，请按控件编号操作或切换逐步确认。")
        control = candidates[0]
        # Also constrain virtual UIA controls to the actual client child at this point.
        node = _find(hit, api, s, control, stop)
        if _native(node) not in (0, h):
            raise d.DesktopError(_CHANGED)
        _apply(s, node, control, a, stop)
        return
    if drag:
        if hit.CurrentControlType not in _SURFACE or len(controls) >= 128:
            raise d.DesktopError(_UNSUPPORTED)
        _drag(s, h, start, end, controls, stop)
        return
    steps = a["steps"]
    scroller = _scroll_provider(api, root, s, hit, targets, stop)
    if scroller:
        amount = d._UI.ScrollAmount_SmallDecrement if steps > 0 else d._UI.ScrollAmount_SmallIncrement
        for _ in range(abs(steps)):
            _guard(s, stop, h)
            scroller.Scroll(d._UI.ScrollAmount_NoAmount, amount)
    else:
        # DefWindowProc may forward wheel events to the native parent.
        if d.foreground_root(s.hwnd) != s.hwnd:
            raise d.DesktopError("此子窗口不支持独立后台滚动。")
        if _recipient(s, start, stop) != h:
            raise d.DesktopError(_CHANGED)
        _message(h, wc.WM_MOUSEWHEEL, ((steps * wc.WHEEL_DELTA) & 65535) << 16, _packed(*start))


def execute(snapshot: d.Snapshot, action: dict, stop=None) -> None:
    """Perform one local step on a worker and leave result verification to the next frame."""
    d._checkpoint(stop)
    if not isinstance(action, dict):
        raise d.DesktopError("无效操作。")
    a = action.copy()
    s = snapshot
    d.describe(s, a)
    if a["type"] in ("open", "move"):
        raise d.DesktopError("请通过资源管理器任务执行文件操作。")
    if a["type"] == "key":
        raise d.DesktopError("后台操作不发送全局按键。请使用控件编号或滚动。")
    if not d._actions.acquire(blocking=False):
        raise d.DesktopError("上一动作尚未结束。")
    try:
        with explorer_controls.apartment(s), d._session() as api:
            _guard(s, stop)
            root = api.ElementFromHandle(s.hwnd)
            if not explorer_controls.safe_view(s, root):
                _safe(root)
            root_window = d.foreground_root(s.hwnd)
            before = input_focus.current()
            if "id" in a:
                control = d._control(s, a)
                node = _find(root, api, s, control, stop)
                _apply(s, node, control, a, stop)
            else:
                _coordinates(s, a, api, root, stop)
            input_focus.verify(before, input_focus.current(), root_window)
    finally:
        d._actions.release()
