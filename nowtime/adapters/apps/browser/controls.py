"""Bind a verified UIA control to the user's dedicated browser, never a personal profile."""

from __future__ import annotations

import win32gui as gui

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus
from nowtime.adapters.apps.browser import session as web_session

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


def dispatch(s, node, control, action, stop):
    if not is_browser(s):
        return False
    from nowtime.adapters.windows import background as bg

    session = web_session.find(s.hwnd)
    if not session:
        raise d.DesktopError("此浏览器可能抢走焦点。请在共享设置中打开独立协作浏览器，或选择逐步确认。")
    if not control.name or control.role not in (50000, 50002, 50004):
        raise d.DesktopError("协作浏览器仅支持网页按钮、复选框和普通空白输入框。")
    d._checkpoint(stop)
    if input_focus.current().foreground == session.hwnd:
        raise d.DesktopError("请把输入焦点放到其他窗口，再让桌宠在后台处理网页。")
    with d._session() as api:
        h = _renderer(api, node)
        if not d.within(s.hwnd, h) or not gui.IsWindowVisible(h):
            raise d.DesktopError(NOT_VISIBLE)
        pos = d._point(s, action) if "x" in action else control.center
        if not bg._inside(control.box, pos) or bg._recipient(s, pos, stop) != h:
            raise d.DesktopError(NOT_VISIBLE)
        matches = [
            n
            for n in d._scan(api, s.hwnd, s.rect, False)
            if bg._inside(n.box, pos) and (n.role in bg._CLICKABLE or n.role == 50004 or n.blocked)
        ]
        if matches != [control]:
            raise d.DesktopError("网页控件重叠或内容已更新，已暂停。")
        bg._safe(node)
        if control.role == bg._TOGGLE:
            bg._verify_toggle(node, control)
        bg._guard(s, stop, h)
        if _renderer(api, node) != h or bg._recipient(s, pos, stop) != h:
            raise d.DesktopError(NOT_VISIBLE)
        d._checkpoint(stop)
        session.invoke(s, h, control, action, stop)
        return True
