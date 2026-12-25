"""Offline admission tests for Explorer's built-in localized 'Shell' pane name."""


from __future__ import annotations

from nowtime.adapters.windows import controls as uia
import unittest
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pythoncom
from win32com.client import dynamic

from nowtime.adapters.windows import background as bg
from nowtime.adapters.apps.browser import controls as browser_controls
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.apps.explorer import controls as ex


class ExplorerViewTests(unittest.TestCase):
    def setUp(self):
        self.snap = d.Snapshot(22, "项目 › 文件视图", 40, (0, 0, 80, 90), (), None, 0)
        self.pane = SimpleNamespace(
            CurrentControlType=50033,
            CurrentClassName="DUIListView",
            CurrentName="Shell 文件夹视图",
            CurrentIsPassword=False,
            CurrentIsOffscreen=False,
            CurrentIsEnabled=True,
            CurrentNativeWindowHandle=22,
            CurrentProcessId=40,
        )
        self.classes = {20: "CabinetWClass", 22: "SHELLDLL_DefView"}
        self.pids = {20: 40, 22: 40}
        self.path = r"C:\Windows\explorer.exe"
        self.handle = MagicMock()
        self.enterContext(patch.object(ex.gui, "GetClassName", side_effect=self.classes.get))
        self.enterContext(patch.object(d, "foreground_root", return_value=20))
        self.enterContext(patch.object(d, "within", side_effect=lambda scope, h: h == scope))
        self.enterContext(
            patch.object(
                ex.win32process, "GetWindowThreadProcessId", side_effect=lambda h: (100, self.pids[h])
            )
        )
        self.enterContext(patch.object(ex.win32api, "GetWindowsDirectory", return_value=r"C:\Windows"))
        self.open = self.enterContext(
            patch.object(ex.win32api, "OpenProcess", return_value=self.handle)
        )
        self.query = self.enterContext(patch.object(d, "_query_path", side_effect=self.get_path))

    def get_path(self, handle, flags, buffer, size):
        buffer.value = self.path
        return True

    def test_localized_system_pane_and_cleanup(self):
        for name in ("Shell Folder View", "Shell 文件夹视图"):
            self.pane.CurrentName = name
            self.assertTrue(ex.safe_view(self.snap, self.pane))
            self.assertRegex(name, d._RISK)
        self.assertEqual(self.handle.Close.call_count, 2)

    def test_spoofed_path_or_process_query_failure(self):
        for path in (r"C:\Other\explorer.exe", r"C:\Windows\unknown.exe", r"D:\Windows\explorer.exe"):
            self.path = path
            self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.query.side_effect = OSError()
        self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.assertEqual(self.handle.Close.call_count, 4)
        self.open.side_effect = PermissionError()
        self.assertFalse(ex.safe_view(self.snap, self.pane))

    def test_different_scope_and_owner(self):
        self.assertFalse(ex.safe_view(replace(self.snap, hwnd=88), self.pane))
        self.assertFalse(ex.safe_view(replace(self.snap, pid=10), self.pane))
        self.assertFalse(ex.safe_view(replace(self.snap, title="shell"), self.pane))
        self.assertFalse(ex.safe_view(replace(self.snap, title="密码"), self.pane))
        self.pids[20] = 77
        self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.pids[20] = 40
        self.classes[20] = "FakeCabinet"
        self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.classes[20] = "CabinetWClass"
        self.classes[22] = "FakePane"
        self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.open.assert_not_called()

    def test_fake_shell_title_protected_or_disabled_controls(self):
        for key, invalid in (
            ("CurrentName", "Shell 文件夹视图 (Fake)"),
            ("CurrentControlType", 50007),
            ("CurrentClassName", "FakeClass"),
            ("CurrentNativeWindowHandle", 0),
            ("CurrentProcessId", 100),
            ("CurrentIsPassword", True),
            ("CurrentIsOffscreen", True),
            ("CurrentIsEnabled", False),
        ):
            with self.subTest(key=key), patch.object(self.pane, key, invalid):
                self.assertFalse(ex.safe_view(self.snap, self.pane))
        self.open.assert_not_called()


class ShellSelectionTests(unittest.TestCase):
    """No real COM dispatch, steering of application windows, or system input."""

    def setUp(self):
        self.item = d.Control(
            50007, "列表项", "星期一", (10, 20, 90, 50), (41,), True, False, selected=False
        )
        self.snap = d.Snapshot(
            22, "测试 › 文件视图", 40, (0, 0, 300, 160), (self.item,), None, monotonic()
        )
        self.node = SimpleNamespace(CurrentName=self.item.name)
        self.stop = Event()
        self.enterContext(patch.object(d, "foreground_root", return_value=20))
        self.enterContext(patch.object(ex.gui, "IsWindow", return_value=True))
        self.enterContext(
            patch.object(
                ex.gui,
                "GetClassName",
                side_effect={20: "CabinetWClass", 22: "SHELLDLL_DefView"}.__getitem__,
            )
        )
        self.enterContext(
            patch.object(ex.gui, "GetParent", side_effect=AssertionError("outside fixture"))
        )
        self.enterContext(patch.object(ex, "safe_view", return_value=True))
        self.api = self.enterContext(patch.object(d, "_session")).return_value.__enter__.return_value
        self.init = self.enterContext(patch.object(pythoncom, "CoInitializeEx"))
        self.uninit = self.enterContext(patch.object(pythoncom, "CoUninitialize"))
        self.enterContext(patch.object(uia, "recipient", return_value=self.snap.hwnd))
        self.find = self.enterContext(patch.object(uia, "find", return_value=self.node))
        self.guard = self.enterContext(patch.object(uia, "guard"))
        self.pattern = SimpleNamespace(CurrentIsSelected=False)
        self.enterContext(patch.object(uia, "pattern", return_value=self.pattern))
        self.dispatch = self.enterContext(patch.object(dynamic, "Dispatch"))
        self.windows = self.dispatch.return_value.Windows.return_value
        self.windows.Count = 1
        self.window = self.windows.Item.return_value
        self.window.HWND = 20
        self.browser = self.window._oleobj_.QueryInterface.return_value.QueryService.return_value
        self.view = self.browser.QueryActiveShellView.return_value
        self.view.GetWindow.return_value = 22
        self.doc = self.window.Document
        self.folder_item = SimpleNamespace(
            Name=self.item.name, Path=r"D:\fixture\星期一", IsFileSystem=True
        )
        self.doc.Folder.ParseName.return_value = self.folder_item

    def select(self):
        ex.select(self.snap, self.node, self.item, self.stop)

    def test_sta_balanced_even_when_action_raises(self):
        with patch.object(ex, "explorer", return_value=False), ex.apartment(self.snap):
            self.init.assert_not_called()
        self.uninit.assert_not_called()
        with self.assertRaisesRegex(ValueError, "inside"), ex.apartment(self.snap):
            self.init.assert_called_once_with(pythoncom.COINIT_APARTMENTTHREADED)
            self.uninit.assert_not_called()
            raise ValueError("inside")
        self.uninit.assert_called_once_with()

    def test_incompatible_com_apartment_never_runs_or_uninitializes_existing_owner(self):
        self.init.side_effect = pythoncom.com_error(-2147417850, "RPC_E_CHANGED_MODE", None, None)
        with self.assertRaises(d.DesktopError), ex.apartment(self.snap):
            self.fail("Action ran after STA initialization failed")
        self.uninit.assert_not_called()

    def test_no_take_focus_flags_and_identity_rechecked_before_dispatch(self):
        def commit(item, flags):
            self.assertIs(item, self.folder_item)
            self.assertEqual(flags, 0x40000000 | 0x1 | 0x4)  # SVSI_NOTAKEFOCUS, SELECT, DESELECTOTHERS.
            self.assertFalse(flags & 0x10)  # No SVSI_FOCUSED.
            self.assertGreaterEqual(self.browser.QueryActiveShellView.call_count, 2)
            self.find.assert_called_once_with(
                self.api.ElementFromHandle.return_value, self.api, self.snap, self.item, self.stop
            )
            self.guard.assert_called_once_with(self.snap, self.stop, 22)
            self.pattern.CurrentIsSelected = True

        self.doc.SelectItem.side_effect = commit
        self.select()
        self.doc.Folder.ParseName.assert_called_once_with(self.item.name)
        self.doc.SelectItem.assert_called_once()

    def test_stale_owner_wrong_tab_and_tab_switch_during_lookup(self):
        self.window.HWND = 90
        with self.assertRaises(d.DesktopError):
            self.select()
        self.browser.QueryActiveShellView.assert_not_called()
        self.window.HWND = 20
        self.view.GetWindow.return_value = 99
        with self.assertRaises(d.DesktopError):
            self.select()
        self.doc.Folder.ParseName.assert_not_called()
        self.view.GetWindow.side_effect = [22, 99]
        with self.assertRaises(d.DesktopError):
            self.select()
        self.doc.SelectItem.assert_not_called()

    def test_bad_labels_and_invalid_shell_items(self):
        for invalid in ("", ".", "..", "x" * 96, "a/b", r"a\b", "D:x"):
            with self.subTest(name=invalid), self.assertRaises(d.DesktopError):
                ex.select(
                    self.snap,
                    SimpleNamespace(CurrentName=invalid),
                    replace(self.item, name=invalid),
                    self.stop,
                )
        for node in (
            replace(self.item, role=50000),
            replace(self.item, selected=None),
            replace(self.item, selected=True),
            replace(self.item, name="改名"),
        ):
            with self.assertRaises(d.DesktopError):
                ex.select(self.snap, self.node, node, self.stop)
        self.dispatch.assert_not_called()
        for item in [
            None,
            SimpleNamespace(Name="其他文件", Path=r"D:\fixture\其他文件", IsFileSystem=True),
        ]:
            self.doc.Folder.ParseName.return_value = item
            with self.assertRaises(d.DesktopError):
                self.select()
        self.doc.SelectItem.assert_not_called()

    def test_selection_changed_or_cancelled_before_commit(self):
        self.pattern.CurrentIsSelected = True
        with self.assertRaises(d.DesktopError):
            self.select()
        self.pattern.CurrentIsSelected = False
        self.stop.set()
        with self.assertRaises(d.DesktopError):
            self.select()
        self.stop.clear()
        self.guard.side_effect = d.DesktopError("目标失效")
        with self.assertRaises(d.DesktopError):
            self.select()
        self.doc.SelectItem.assert_not_called()

    def test_unconfirmed_selection_is_never_retried(self):
        self.windows.Count = 3
        with self.assertRaises(d.DesktopError):
            self.select()
        self.doc.SelectItem.assert_called_once()
        self.windows.Item.assert_called_once_with(0)

    def test_no_global_keys_typing_scroll_or_drag_fallback(self):
        with (
            patch.object(d, "_send", side_effect=AssertionError("system input")),
            patch.object(browser_controls, "dispatch", return_value=False),
            patch.object(browser_controls, "is_browser", return_value=False),
            patch.object(bg, "_fill", side_effect=AssertionError("typing")),
            patch.object(ex, "select") as selection,
        ):
            with self.assertRaises(d.DesktopError):
                bg.execute(self.snap, dict(type="key", key="left"), self.stop)
            with self.assertRaises(d.DesktopError):
                bg._apply(self.snap, self.node, self.item, dict(type="type", text="备注"), self.stop)
            for kind in ("scroll", "drag"):
                with self.assertRaises(d.DesktopError):
                    bg._coordinates(self.snap, dict(type=kind), self.api, None, self.stop)
            selection.assert_not_called()
            self.dispatch.assert_not_called()
