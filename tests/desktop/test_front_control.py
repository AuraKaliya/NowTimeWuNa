"""合成前台控制场景，任何路径均不接入真实键鼠。"""

from dataclasses import replace
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import control, foreground as desktop, input_focus
from nowtime.adapters.windows.handler import WindowHandler
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.conversation.turns import proposal
from nowtime.application.ports.actions import ActionRequest, Match
from nowtime.application.session import Options
from nowtime.core.observation import Takeover
from tests.support.session_frames import frame, SRC


class ControlRouteTests(TestCase):
    def setUp(self):
        """所有外部窗口调用均替换为有确定结果的本机替身。"""
        self.snap = frame(1).snapshot
        self.action = {"type": "click", "id": 1}
        self.ctx = ExecutionContext("one", threading.Event(), Mock())
        self.enterContext(patch.object(desktop, "_session"))
        self.enterContext(patch.object(desktop, "_guard"))
        self.enterContext(patch.object(control.background.explorer_controls, "explorer", return_value=False))
        self.enterContext(patch.object(control.controls, "verify_toggle"))
        self.enterContext(patch.object(control, "_target", return_value=(Mock(), self.snap.controls[0], self.action)))
        self.system = self.enterContext(patch.object(desktop, "execute"))
        self.virtual = self.enterContext(patch.object(control.background, "_apply", return_value=True))

    def test_browser_needs_new_control_grant(self):
        """同一浏览器窗口只有新授权才能进入自主前台执行。"""
        with self.assertRaises(ValueError):
            Options(SRC, foreground_control=True)
        plan = proposal(self.snap, self.action, autonomous=True)
        old = ActionRequest(plan, True)
        with patch.object(desktop, "is_browser", return_value=True):
            self.assertEqual(WindowHandler().match(old, self.snap), Match.BLOCKED)
            self.assertEqual(WindowHandler().match(replace(old, foreground_control=True), self.snap), Match.OWNED)

    def test_virtual_first(self):
        """具有切换能力时只提交一次定向操作。"""
        with patch.object(control, "_supports", return_value=True):
            self.assertIs(control.perform(self.snap, self.action, self.ctx, navigation=False), True)
        self.virtual.assert_called_once()
        self.system.assert_not_called()

    def test_missing_pattern_uses_system_before_submission(self):
        """只有确认控件能力缺失且未发出时，才能切到系统键鼠。"""
        with patch.object(control, "_supports", return_value=False):
            control.perform(self.snap, self.action, self.ctx, navigation=False)
        self.virtual.assert_not_called()
        self.system.assert_called_once_with(self.snap, self.action, stop=self.ctx,
                                            require_focus=True, auto=False, controlled=True)

    def test_no_replay_ambiguous_or_uncertain(self):
        """已发送、回执未知、能力不明、未经批准的导航均不补点。"""
        with patch.object(control, "_supports", side_effect=OSError()):
            with self.assertRaises(OSError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        with patch.object(desktop, "auto_allowed", return_value=False):
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=True)
        with patch.object(control, "_supports", return_value=True):
            self.virtual.return_value = None
            self.assertIsNone(control.perform(self.snap, self.action, self.ctx, navigation=False))
            self.ctx.before_write()
            self.virtual.side_effect = desktop.DesktopError("提交后超时")
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        with patch.object(control, "_supports", return_value=False):
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        self.system.assert_not_called()

    def test_scoped_foreground(self):
        """只有当前执行线程获准使用目标前台，焦点变化和退出后恢复原有保护。"""
        route = input_focus.Routing(5, 5, 0)
        with patch.object(desktop, "foreground_root", return_value=5), patch.object(
                input_focus, "current", return_value=route) as current:
            with input_focus.control_scope(self.snap):
                self.assertEqual(input_focus.require_background(5), route)
                current.return_value = replace(route, foreground=9)
                with self.assertRaises(Takeover):
                    input_focus.require_background(5)
            current.return_value = route
            with self.assertRaises(Takeover):
                input_focus.require_background(5)

    def test_key_and_reviewed_only_with_grant(self):
        """原自主任务不可请求系统按键，新授权仍不接受任意组合键或提交。"""
        for action in ({"type": "key", "key": "tab"}, {"type": "right_click", "id": 1}):
            with self.assertRaises(desktop.DesktopError):
                proposal(self.snap, action, autonomous=True)
            self.assertEqual(proposal(self.snap, action, autonomous=True, foreground_control=True).action, action)
        for key in ("enter", "win+r"):
            with self.assertRaises(desktop.DesktopError):
                proposal(self.snap, {"type": "key", "key": key}, autonomous=True, foreground_control=True)
