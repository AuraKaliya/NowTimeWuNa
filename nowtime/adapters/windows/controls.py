"""后台控件的定位、校验和所属窗口核对。"""

from __future__ import annotations
import re
from array import array
import win32con as wc
import win32gui as gui
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus
from nowtime.core.observation import Reobserve


BUTTON = 50000
TOGGLE = 50002
SELECTION = {50007, 50013, 50019, 50024, 50029}
CLICKABLE = SELECTION | {BUTTON, TOGGLE, 50005, 50011, 50031}


HIGH_IMPACT = re.compile(
    r"同意|批准|信任|允许|确认|授权|注销|上传|分享|转发|回复|传送|发出|清除|重置|永久|移除|订阅|"
    r"^(?:是|确定|yes|ok)\s*(?:\(&.\))?$|\b(confirm|reply|forward|allow|subscribe)\b|"
    r"\b(approve|accept|trust|post|upload|share|clear|reset|log out|sign out|unsubscribe)\b",
    re.I,
)
UNSUPPORTED = "这里不支持后台操作。可切换到逐步确认模式，或手动完成。"
CHANGED = "目标控件或窗口已改变，已暂停后台操作。"


def inside(rect, pos):
    """检查客户区是否包含指定位置。"""
    x, y = pos
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def click_target(snapshot, targets, point):
    """在授权画面和提交前的扫描中核对同一个可点击对象，拒绝按面积猜测。"""
    initial = [c for c in snapshot.controls if inside(c.box, point) and c.role in CLICKABLE]
    current = [c for c in targets if c.role in CLICKABLE]
    if len(current) > 1 or len(initial) > 1:
        raise Reobserve("这个位置有多个重叠控件。请按最新画面的控件编号重新定位。",
                        reason="ambiguous_control")
    if not current:
        if any(c.role in d._EDITABLE for c in targets):
            detail = "这里是编辑区。填写空白输入框时请指定控件和文字。"
        elif any(c.range_value is not None for c in targets):
            detail = "这里是数值控件。请指定控件和目标值。"
        else:
            detail = "这里没有可核实的后台点击目标。请检查软件的可用操作或选择可识别的控件。"
        raise Reobserve(detail, reason="missing_control")
    if current != initial:
        raise Reobserve("这个位置的控件已经改变，原点击未发出。请根据新画面核对目标。",
                        reason="changed_control")
    return current[0]


def read_after(node, control, provider=None, text=None):
    """只在原对象上核对勾选、选择或填写效果。提供者已失效时保留未核实状态。"""
    try:
        if node.CurrentControlType != control.role or tuple(node.GetRuntimeId() or ()) != control.runtime_id:
            return None
        safe(node)
        if text is not None:
            # 仅对本次填写的空白框做本机等值比较，不将内容放入回执。
            return True if provider.CurrentValue == text else None
        if d._clean(node.CurrentName) != control.name:
            return None
        if control.role == TOGGLE:
            value = node.GetCurrentPropertyValueEx(d._UI.UIA_ToggleToggleStatePropertyId, True)
            if type(value) is int and value == 1 - int(control.checked):
                return True
        if control.role in SELECTION and provider:
            selected = provider.CurrentIsSelected
            if type(selected) in (int, bool) and selected in (1, -1):
                return True
    except (OSError, ValueError, d.comtypes.COMError, d.DesktopError):
        pass
    return None


def native(node):
    """取出控件的原生窗口句柄。"""
    return int(node.CurrentNativeWindowHandle or 0) & 0xFFFFFFFF


def guard(s, stop, h=None):
    """复核窗口身份、控件归属和后台输入条件。"""
    d._checkpoint(stop)
    if d._target(s.hwnd) != (s.pid, s.title) or d._rect(s.hwnd) != s.rect:
        raise d.DesktopError(CHANGED)
    if h and h != s.hwnd:
        if not (d.within(s.hwnd, h) and gui.IsWindowVisible(h) and gui.IsWindowEnabled(h)):
            raise d.DesktopError(CHANGED)
        d._verify_component(s, h)
    input_focus.require_background(d.foreground_root(s.hwnd))
    d._checkpoint(stop)


def pattern(node, name):
    """读取控件支持的 UI Automation 模式。"""
    try:
        unknown = node.GetCurrentPattern(getattr(d._UI, "UIA_" + name + "PatternId"))
        if unknown:
            return unknown.QueryInterface(getattr(d._UI, "IUIAutomation" + name + "Pattern"))
    except (OSError, ValueError, d.comtypes.COMError):
        pass
    return None


def safe(node):
    """检查控件是否可见并适合后台操作。"""
    d._check_node(node)
    if node.CurrentIsOffscreen or HIGH_IMPACT.search(node.CurrentName or ""):
        raise d.DesktopError("目标不可见或涉及敏感操作，请手动完成。")


def find(root, api, s, control, stop, *, file_view=False, scope_error=None):
    """在选定子树内按 RuntimeId 重新定位控件。"""
    if not control.enabled or (control.blocked and not file_view) or not control.runtime_id:
        raise d.DesktopError(CHANGED)
    cond = api.CreatePropertyCondition(d._UI.UIA_RuntimeIdPropertyId, array("i", control.runtime_id))
    node = root.FindFirst(d._UI.TreeScope_Subtree, cond)
    if not node:
        raise d.DesktopError(CHANGED)
    if file_view:
        if not node.CurrentIsEnabled or node.CurrentIsOffscreen or node.CurrentIsPassword:
            raise d.DesktopError(CHANGED)
    else:
        safe(node)
    rect = node.CurrentBoundingRectangle
    x, y, r, b = s.rect
    bounds = max(x, rect.left), max(y, rect.top), min(r, rect.right), min(b, rect.bottom)
    if (
        tuple(node.GetRuntimeId()) != control.runtime_id
        or node.CurrentControlType != control.role
        or d._clean(node.CurrentName) != control.name
        or bounds != control.box
    ):
        raise d.DesktopError(CHANGED)
    h = native(node)
    try:
        d._verify_focus_scope(api, s, node)
    except d.DesktopError:
        message = scope_error(s) if scope_error is not None else None
        if message:
            raise d.DesktopError(message) from None
        raise
    if file_view:
        # 文件接口只核对对象，不向前台应用或输入队列发送鼠标消息。
        d._checkpoint(stop)
    else:
        guard(s, stop, h)
    return node


def set_state(s, node, control, action, stop):
    """写入有明确目标值的状态。核对原值、读回新值，拒绝未知或重复的切换。"""
    kind = action["type"]
    if kind == "set_range":
        provider = pattern(node, "RangeValue")
        expected, wanted = control.range_value, action["value"]
        if (not provider or provider.CurrentIsReadOnly
                or not provider.CurrentMinimum <= wanted <= provider.CurrentMaximum):
            raise d.DesktopError("该控件只读或超出可调整范围。")
        getter, method, args = "CurrentValue", "SetValue", (wanted,)
    elif kind in ("expand", "collapse"):
        provider = pattern(node, "ExpandCollapse")
        expected, wanted = int(control.expanded), int(kind == "expand")
        getter, method, args = "CurrentExpandCollapseState", "Expand" if wanted else "Collapse", ()
    elif kind in ("add_selection", "remove_selection"):
        provider = pattern(node, "SelectionItem")
        expected, wanted = control.selected, kind == "add_selection"
        selection = pattern(provider.CurrentSelectionContainer, "Selection") if provider else None
        if not selection or not selection.CurrentCanSelectMultiple:
            raise d.DesktopError("列表未开放多选。")
        getter, method, args = "CurrentIsSelected", "AddToSelection" if wanted else "RemoveFromSelection", ()
    else:
        raise d.DesktopError(UNSUPPORTED)
    if not provider:
        raise d.DesktopError(UNSUPPORTED)
    safe(node)
    guard(s, stop, native(node))
    if tuple(node.GetRuntimeId()) != control.runtime_id or getattr(provider, getter) != expected:
        raise d.DesktopError(CHANGED)
    if expected != wanted:
        d.begin_input(stop)
        getattr(provider, method)(*args)
    if tuple(node.GetRuntimeId()) != control.runtime_id or getattr(provider, getter) != wanted:
        raise d.DesktopError("未能核实控件的新状态，请重新观察。")
    return True


def verify_toggle(node, control):
    """比较控件实际勾选值与本帧记录。"""
    if control.checked is None:
        raise d.DesktopError("无法确认原有勾选状态，已暂停。")
    value = node.GetCurrentPropertyValueEx(d._UI.UIA_ToggleToggleStatePropertyId, True)
    if type(value) is not int or value != int(control.checked):
        raise d.DesktopError("勾选状态已改变，请重新观察。")


def recipient(s, pos, stop):
    """按客户区层级查找实际接收输入的子窗口。"""
    h = s.hwnd
    for _ in range(32):
        local = gui.ScreenToClient(h, pos)
        if not inside(gui.GetClientRect(h), local):
            raise d.DesktopError(CHANGED)
        child = gui.ChildWindowFromPointEx(h, local, wc.CWP_SKIPINVISIBLE)
        if not child:
            raise d.DesktopError(CHANGED)
        if child == h:
            guard(s, stop, h)
            return h
        if not gui.IsWindowEnabled(child) or not d.within(s.hwnd, child):
            raise d.DesktopError(CHANGED)
        h = child
    raise d.DesktopError(UNSUPPORTED)
