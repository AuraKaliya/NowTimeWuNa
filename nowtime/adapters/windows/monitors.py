"""显示器枚举、当前边界与受保护控件判定。"""

from __future__ import annotations
import win32api
from nowtime.adapters.windows import foreground as d


def _monitors():
    """枚举系统报告的显示器句柄、区域和名称。"""
    return [
        (int(handle), tuple(rect), f"显示器 {i} · {rect[2] - rect[0]} × {rect[3] - rect[1]}")
        for i, (handle, _, rect) in enumerate(win32api.EnumDisplayMonitors(), 1)
    ]


def list_monitors() -> list[tuple[int, str]]:
    """在物理像素坐标系中列出显示器，不读取屏幕。"""
    old = d._user.SetThreadDpiAwarenessContext(-4)
    try:
        return [(handle, title) for handle, _, title in _monitors()]
    finally:
        if old:
            d._user.SetThreadDpiAwarenessContext(old)


def monitor(handle):
    """按系统句柄查找同一显示器的当前范围。"""
    for candidate, rect, title in _monitors():
        if candidate == handle:
            return rect, title
    raise d.DesktopError("所选显示器已断开，请重新选择。")


def protected(api, hwnd: int):
    """仅检查密码标记，无法核实时保护相应窗口。"""
    try:
        root = api.ElementFromHandle(hwnd)
        condition = api.CreatePropertyCondition(d._UI.UIA_IsPasswordPropertyId, True)
        return bool(root.FindFirst(d._UI.TreeScope_Descendants, condition))
    except Exception:
        return True
