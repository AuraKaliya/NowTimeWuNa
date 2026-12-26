"""Bind a verified UIA control to the user's dedicated browser, never a personal profile."""

from __future__ import annotations

from nowtime.adapters.windows import controls as uia
import win32gui as gui

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus
from nowtime.adapters.apps.browser import session as web_session
from nowtime.core.observation import Takeover

_RENDERER = "Chrome_RenderWidgetHostHWND"
NOT_VISIBLE = "浏览器已隐藏网页或页面发生变化。请保持目标标签页可见，移开遮挡后重试。"


def is_browser(s):
    hwnd = getattr(s, "hwnd", None)
    if not hwnd or not gui.IsWindow(hwnd):
        return False
    cls = gui.GetClassName(hwnd)
    return (
        cls == _RENDERER
        or cls.startswith("Chrome_WidgetWin_")
        or (gui.GetClassName(d.foreground_root(hwnd)).startswith("Chrome_WidgetWin_"))
    )


def _renderer(api, node):
    current = node
    for _ in range(48):
        if not current:
            break
        h = int(current.CurrentNativeWindowHandle or 0) & 0xFFFFFFFF
        if h:
            if gui.IsWindow(h) and gui.GetClassName(h) == _RENDERER:
                return h
            break
        current = api.RawViewWalker.GetParentElement(current)
    raise d.DesktopError("仅可在当前网页内后台操作，请手动使用浏览器工具栏。")


def _managed(s, stop):
    """只接受仍由独立会话拥有的后台窗口。"""
    d._checkpoint(stop)
    session = web_session.find(s.hwnd)
    if not session:
        raise d.DesktopError("此浏览器可能抢走焦点。请在共享设置中打开独立协作浏览器，或选择逐步确认。")
    if input_focus.current().foreground == session.hwnd:
        raise Takeover("请把输入焦点放到其他窗口，再让桌宠在后台处理网页。")
    return session


def _interactive(node):
    """将滑块和编辑框也算作不可穿透的网页控件。"""
    return node.role in uia.CLICKABLE or node.role in (50004, 50015, 50016) or node.blocked


def surface(s, action, api, root, stop):
    """只在同一网页渲染区滚动，拖动另需原帧与当前帧唯一的同一滑块。"""
    session = _managed(s, stop)
    d.describe(s, action)
    if action["type"] not in ("drag", "scroll", "hscroll"):
        raise d.DesktopError("协作网页不支持此手势。")
    start = d._point(s, action)
    points = [start]
    drag = action["type"] == "drag"
    if drag:
        end = d._point(s, action, "to_")
        points = [tuple(round(v + (w - v) * i / 12) for v, w in zip(start, end)) for i in range(13)]
    visible = d._scan(api, s.hwnd, s.rect, True)
    d._compare_points(s, points)
    h = uia.recipient(s, start, stop)
    if gui.GetClassName(h) != _RENDERER or not gui.IsWindowVisible(h) or not d.within(s.hwnd, h):
        raise d.DesktopError(NOT_VISIBLE)
    uia.safe(api.ElementFromHandle(h))
    target = None
    for point in points:
        if uia.recipient(s, point, stop) != h:
            raise d.DesktopError(NOT_VISIBLE)
        hits = [item for item in visible if uia.inside(item.box, point)]
        if any(node.blocked or not node.enabled or uia.HIGH_IMPACT.search(node.name) for node in hits):
            raise d.DesktopError("目标位置含受限或不可用的控件。")
        if drag:
            controls = [node for node in hits if _interactive(node)]
            if (len(controls) != 1 or controls[0].role != 50015 or controls[0].range_value is None
                    or controls[0] not in s.controls or (target is not None and target != controls[0])):
                raise d.DesktopError("网页拖动仅支持同一可见的水平滑块。")
            target = controls[0]
    if target:
        node = uia.find(root, api, s, target, stop)
        if _renderer(api, node) != h:
            raise d.DesktopError(NOT_VISIBLE)
    uia.guard(s, stop, h)
    d._checkpoint(stop)
    return session.invoke(s, h, target, action, stop)


def dispatch(s, node, control, action, stop):
    """返回 None 表示非浏览器，True 和 False 分别表示效果已核实与待核实。"""
    if not is_browser(s):
        return None
    session = _managed(s, stop)
    if not control.name or control.role not in (50000, 50002, 50004, 50015):
        raise d.DesktopError("协作浏览器仅支持网页按钮、复选框、普通文本框和滑块。")
    with d._session() as api:
        h = _renderer(api, node)
        if not d.within(s.hwnd, h) or not gui.IsWindowVisible(h):
            raise d.DesktopError(NOT_VISIBLE)
        pos = d._point(s, action) if "x" in action else control.center
        if not uia.inside(control.box, pos) or uia.recipient(s, pos, stop) != h:
            raise d.DesktopError(NOT_VISIBLE)
        matches = [
            n
            for n in d._scan(api, s.hwnd, s.rect, False)
            if uia.inside(n.box, pos) and _interactive(n)
        ]
        if matches != [control]:
            raise d.DesktopError("网页控件重叠或内容已更新，已暂停。")
        uia.safe(node)
        if control.role == uia.TOGGLE:
            uia.verify_toggle(node, control)
        uia.guard(s, stop, h)
        if _renderer(api, node) != h or uia.recipient(s, pos, stop) != h:
            raise d.DesktopError(NOT_VISIBLE)
        d._checkpoint(stop)
        return session.invoke(s, h, control, action, stop)
