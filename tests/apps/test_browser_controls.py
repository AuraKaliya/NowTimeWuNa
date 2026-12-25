"""Deterministic Chromium isolation checks. No real windows or input."""


from __future__ import annotations

from nowtime.adapters.windows import controls as uia
import unittest
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nowtime.adapters.windows import background as bg
from nowtime.adapters.apps.browser import controls as browser
from nowtime.adapters.apps.browser.handler import BrowserChecklist
from nowtime.application.actions.execution import ExecutionContext
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows.input_focus import Routing


class ChromiumControls(unittest.TestCase):
    def setUp(self):
        self.control = d.Control(50000, "按钮", "展开详情", (10, 20, 60, 40), (5, 6), True, False)
        self.snap = d.Snapshot(111, "测试页面", 8, (0, 0, 800, 600), (self.control,), None, 1.0)
        self.node = SimpleNamespace(CurrentNativeWindowHandle=222)
        self.action = {"type": "click", "id": 1}
        self.stop = Event()
        self.route = Routing(101, 102, 0)
        self.session = Mock(hwnd=self.snap.hwnd, pid=self.snap.pid)
        self.lookup = self.enterContext(
            patch.object(browser.web_session, "find", return_value=self.session)
        )
        self.current = self.enterContext(
            patch.object(browser.input_focus, "current", return_value=self.route)
        )
        self.enterContext(patch.object(browser.gui, "IsWindow", return_value=True))
        self.enterContext(
            patch.object(
                browser.gui,
                "GetClassName",
                side_effect=lambda h: (
                    "Chrome_WidgetWin_1" if h == 111 else "Chrome_RenderWidgetHostHWND"
                ),
            )
        )
        self.enterContext(patch.object(browser.gui, "IsWindowVisible", return_value=True))
        self.within = self.enterContext(patch.object(d, "within", return_value=True))
        self.enterContext(patch.object(d, "_session", return_value=nullcontext(Mock())))
        self.scan = self.enterContext(patch.object(d, "_scan", return_value=self.snap.controls))
        self.enterContext(patch.object(uia, "recipient", return_value=222))
        self.enterContext(patch.object(uia, "safe"))
        self.guard = self.enterContext(patch.object(uia, "guard"))
        self.enterContext(patch.object(uia, "pattern", side_effect=AssertionError("activating UIA")))
        self.message = self.enterContext(
            patch.object(bg, "_message", side_effect=AssertionError("system mouse message"))
        )
        self.enterContext(patch.object(d, "_send", side_effect=AssertionError("system input")))

    def dispatch(self):
        return browser.dispatch(self.snap, self.node, self.control, self.action, self.stop)

    def test_unmanaged_rejected_before_any_action(self):
        self.lookup.return_value = None
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.scan.assert_not_called()
        self.session.invoke.assert_not_called()

    def test_bound_background_click_only_reaches_session(self):
        self.assertTrue(self.dispatch())
        self.lookup.assert_called_once_with(self.snap.hwnd)
        self.session.invoke.assert_called_once_with(
            self.snap, 222, self.control, self.action, self.stop
        )
        self.message.assert_not_called()

    def test_foreground_browser_rejected(self):
        self.current.return_value = replace(self.route, foreground=self.snap.hwnd)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_parked_renderer_and_overlapping_control_refused(self):
        self.within.return_value = False
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.within.return_value = True
        self.scan.return_value = self.snap.controls + (replace(self.control, name="其他按钮"),)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_cancel_before_lookup_or_after_guard(self):
        self.stop.set()
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.scan.assert_not_called()
        self.stop.clear()
        self.guard.side_effect = lambda *_: self.stop.set()
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_unsupported_toolbar_links_and_unknown_hosts_refused(self):
        self.node.CurrentNativeWindowHandle = 111
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.node.CurrentNativeWindowHandle = 222
        self.control = replace(self.control, role=50005)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_text_only_forwarded_to_managed_session(self):
        self.control = replace(self.control, role=50004, name="项目名称")
        self.action = {"type": "type", "id": 1, "text": "春日计划"}
        self.snap = replace(self.snap, controls=(self.control,))
        self.scan.return_value = self.snap.controls
        self.assertTrue(self.dispatch())
        self.session.invoke.assert_called_once_with(
            self.snap, 222, self.control, self.action, self.stop
        )
        self.message.assert_not_called()

    def test_non_browser_does_not_open_managed_session(self):
        with patch.object(browser, "is_browser", return_value=False):
            self.assertFalse(self.dispatch())
        self.lookup.assert_not_called()

    def test_only_managed_sessions_offer_checklist(self):
        check = BrowserChecklist()
        self.session.closed.is_set.return_value = False
        self.session.stalled = False
        self.session.ready.is_set.return_value = True
        boxes = tuple(replace(self.control, role=50002, checked=value, runtime_id=(i,))
                      for i, value in enumerate((True, True, False, None)))
        snap = replace(self.snap, controls=boxes)
        cap = check.inspect(snap)
        self.assertEqual(cap.writes, ())
        cmd = check.command("检查协作窗口勾选状态")
        context = ExecutionContext("read", self.stop, None)
        result = check.apply(snap, cap, cmd, context)
        self.assertEqual(result.submission, "未发出")
        self.assertIn("已勾选 2 个，未勾选 1 个，状态未知 1 个", result.message)
        self.session.invoke.assert_not_called()
        with self.assertRaises(d.DesktopError):
            check.apply(replace(snap, controls=boxes[1:]), cap, cmd, context)
        self.session.closed.is_set.return_value = True
        self.assertIsNone(check.inspect(snap))
        self.lookup.return_value = None
        self.assertIsNone(check.inspect(snap))
