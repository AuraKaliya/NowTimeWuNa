"""Recognize Explorer's built-in folder view without relaxing item-level checks.

The localized pane title contains 'Shell', also matched by the command-line guard.
Only this specific OS-owned container can have that title in autonomous mode.
"""

from __future__ import annotations

from nowtime.adapters.windows import controls as uia
import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import PureWindowsPath

import win32api
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d

_VIEW_NAMES = frozenset({"Shell 文件夹视图", "Shell Folder View"})


def safe_view(s: d.Snapshot, root) -> bool:
    """Allow only a system Explorer file pane in a CabinetWClass owner."""
    try:
        if (
            not root
            or root.CurrentControlType != 50033
            or root.CurrentClassName != "DUIListView"
            or root.CurrentName not in _VIEW_NAMES
            or root.CurrentIsPassword
            or root.CurrentIsOffscreen
            or not root.CurrentIsEnabled
            or d._SECRET.search(s.title)
            or d._RISK.search(s.title)
        ):
            return False
        hwnd = int(root.CurrentNativeWindowHandle or 0) & 0xFFFFFFFF
        owner = d.foreground_root(s.hwnd)
        if (
            not hwnd
            or not d.within(s.hwnd, hwnd)
            or gui.GetClassName(hwnd) != "SHELLDLL_DefView"
            or gui.GetClassName(owner) != "CabinetWClass"
            or root.CurrentProcessId != s.pid
            or any(win32process.GetWindowThreadProcessId(h)[1] != s.pid for h in (hwnd, owner))
        ):
            return False
        handle = win32api.OpenProcess(0x1000, False, s.pid)
        try:
            value = ctypes.create_unicode_buffer(2048)
            size = wintypes.DWORD(len(value))
            if not d._query_path(int(handle), 0, value, ctypes.byref(size)):
                return False
            return PureWindowsPath(value.value) == PureWindowsPath(
                win32api.GetWindowsDirectory(), "explorer.exe"
            )
        finally:
            handle.Close()
    except (
        d.DesktopError,
        gui.error,
        d.comtypes.COMError,
        OSError,
        TypeError,
        ValueError,
        AttributeError,
    ):
        return False


@contextmanager
def apartment(s):
    # IShellView.GetWindow may return RPC_E_CANTCALLOUT_ININPUTSYNCCALL on
    # an MTA worker. Initialize this one action's worker as an STA first.
    if not explorer(s):
        yield
        return
    import pythoncom

    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    except pythoncom.com_error:
        raise d.DesktopError("资源管理器需要独立的操作线程，请停止后重试。") from None
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def explorer(s):
    return bool(
        s.hwnd
        and gui.IsWindow(s.hwnd)
        and gui.GetClassName(d.foreground_root(s.hwnd)) == "CabinetWClass"
    )


def select(s, node, control, stop):
    """Select without setting the keyboard focus: SVSI_NOTAKEFOCUS | SELECT | DESELECTOTHERS."""
    import pythoncom
    from win32com.client import dynamic
    from win32com.shell import shell


    if (
        control.role not in (50007, 50029)
        or control.selected is None
        or not control.name
        or control.name in (".", "..")
        or len(control.name) >= 96
        or any(c in control.name for c in "/\\:")
        or control.name != node.CurrentName
    ):
        raise d.DesktopError("资源管理器后台操作只支持选择可核对的文件或文件夹。")
    if sum(n.role in (50007, 50029) and n.name == control.name for n in s.controls) != 1:
        raise d.DesktopError("检测到同名项目，请显示扩展名后重试。")
    if control.selected:
        raise d.DesktopError("该项目已经选中。")
    owner = d.foreground_root(s.hwnd)
    with d._session() as api:
        view_handle = uia.recipient(s, control.center, stop)
        while (
            view_handle and view_handle != owner and gui.GetClassName(view_handle) != "SHELLDLL_DefView"
        ):
            view_handle = gui.GetParent(view_handle)
        if not view_handle or not safe_view(s, api.ElementFromHandle(view_handle)):
            raise d.DesktopError("请直接选择资源管理器的文件视图。")
        svs = dynamic.Dispatch("Shell.Application").Windows()
        for i in range(svs.Count):
            d._checkpoint(stop)
            try:
                window = svs.Item(i)
                if not window or int(window.HWND) != owner:
                    continue
                sp = window._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
                sb = sp.QueryService(shell.SID_STopLevelBrowser, shell.IID_IShellBrowser)
                view = sb.QueryActiveShellView()
                if view.GetWindow() != view_handle:
                    continue
            except (pythoncom.com_error, AttributeError, TypeError):
                continue
            doc = window.Document
            item = doc.Folder.ParseName(control.name)
            if (
                item is None
                or item.Name != control.name
                or not item.IsFileSystem
                or PureWindowsPath(item.Path).name != control.name
            ):
                raise d.DesktopError("无法唯一定位文件名，请在文件视图中显示完整名称。")
            current = uia.find(api.ElementFromHandle(view_handle), api, s, control, stop)
            pattern = uia.pattern(current, "SelectionItem")
            if (
                not pattern
                or pattern.CurrentIsSelected
                or sb.QueryActiveShellView().GetWindow() != view_handle
            ):
                raise d.DesktopError("文件视图或选中状态已变，已暂停。")
            uia.guard(s, stop, view_handle)
            d.begin_input(stop)
            doc.SelectItem(item, 0x40000005)
            if not pattern.CurrentIsSelected:
                raise d.DesktopError("资源管理器没有确认选中，请核对当前窗口。")
            return
    raise d.DesktopError("无法核对资源管理器的当前标签，请选择独立窗口的文件视图。")
