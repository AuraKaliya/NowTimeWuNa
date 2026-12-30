"""独立设备活动、暂停、明确恢复和连续 Esc 的离线回归。"""

from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import user_input
from nowtime.application.actions import handover, dispatch
from nowtime.application.actions.execution import ActionFence
from nowtime.application.session import Options
from nowtime.ui.input_control import ControlMonitor
from tests.support.session_frames import SRC


def owner():
    """提供当前任务与独立的模拟窗口，不订阅真实设备。"""
    session = SimpleNamespace(options=Options(SRC, operate=True, autonomous=True, foreground_control=True),
                              control_paused=False, last_user="勾选显示行号", session_id="first",
                              collaboration=Mock(), feed=Mock(), goal=None, suspend=Mock(), lesson=None)
    return SimpleNamespace(session=session, action_fence=ActionFence(), stop=Event(), supersede_voice=Mock(),
                           panel=Mock(), hold=Mock(), refresh=Mock(), disarm=Mock(), modal=False,
                           pending=None, busy=True, steps=[], working=False)


class HandoverTests(TestCase):
    def test_escape_counts_releases_and_resets(self):
        """单按暂停，长按不退，超过一秒重新计数。"""
        pair = handover.EscapeSequence()
        self.assertEqual(pair.update(True, 0), "pause")
        self.assertIsNone(pair.update(True, 0.3))
        self.assertIsNone(pair.update(False, 0.5))
        self.assertEqual(pair.update(True, 1.3), "pause")
        self.assertIsNone(pair.update(False, 1.4))
        self.assertEqual(pair.update(True, 1.8), "end")

    def test_two_escape_presses_cannot_span_sessions(self):
        """同一会话才可由第二次 Esc 撤销共享。"""
        c = owner()
        monitor = ControlMonitor(c)
        monitor.escape_key(True)
        monitor.escape_key(True)
        self.assertTrue(c.session.control_paused)
        c.disarm.assert_not_called()
        monitor.escape_key(False)
        c.session.session_id = "second"
        monitor.escape_key(True)
        c.disarm.assert_not_called()
        monitor.escape_key(False)
        monitor.escape_key(True)
        c.disarm.assert_called_once()

    def test_control_escape_uses_a_single_source(self):
        """同一物理按键的面板事件、轮询和设备通知交错时也只能计一次。"""
        c = owner()
        monitor = ControlMonitor(c)
        monitor.input = SimpleNamespace(window=10)
        with patch("nowtime.ui.input_control.win32gui.GetForegroundWindow", return_value=5):
            monitor.physical_event("esc-down")
            monitor.poll(False)
            monitor.panel_escape(True)
            monitor.physical_event("esc-up")
            monitor.panel_escape(False)
            c.disarm.assert_not_called()
            monitor.physical_event("esc-down")
            c.disarm.assert_called_once()

    def test_input_never_resumes_on_idle(self):
        """用户动作先设置取消，不接受旧提议或含糊的恢复表达。"""
        c = owner()
        monitor = ControlMonitor(c)
        monitor.physical_event("move")
        self.assertTrue(c.stop.is_set())
        self.assertTrue(handover.paused(c))
        c.hold.assert_called_once()
        self.assertFalse(dispatch.queue(c, object(), 1))
        for words in ("继续吗？", "请不要继续", "刚刚做到了哪里", "我来操作", "继续删除文件"):
            self.assertIsNone(handover.resume(c, words))
        c.session.feed.refresh.assert_not_called()
        self.assertEqual(handover.resume(c, "请继续。"), "勾选显示行号")
        self.assertFalse(handover.paused(c))
        c.session.feed.refresh.assert_called_once()
        c.session.collaboration.local.assert_called_once_with("交还操作")

    def test_resume_waits_for_exit_without_replaying(self):
        """已有输入必须等实际退出，重新核对而不重发原操作。"""
        c = owner()
        c.action_fence.start()
        handover.take_over(c)
        self.assertIsNone(handover.resume(c, "继续"))
        c.action_fence.finish()
        self.assertEqual(handover.resume(c, "继续"), "继续")
        self.assertFalse(c.session.control_paused)

    def test_focus_change_yields(self):
        """授权切窗不触发接管，用户主动离开目标时暂停。"""
        c = owner()
        monitor = ControlMonitor(c)
        with patch("nowtime.ui.input_control.desktop.foreground_root", return_value=5), patch(
                "nowtime.ui.input_control.win32gui.GetForegroundWindow", side_effect=(5, 10)):
            monitor.activated(5)
            monitor.poll(False)
            self.assertFalse(c.session.control_paused)
            monitor.poll(False)
        self.assertTrue(c.session.control_paused)

    def test_raw_notification_contains_no_text(self):
        """模拟无设备的合成消息、物理移动、按键与释放，只返回事件类别。"""
        body = bytearray(24)
        body[12] = 1
        self.assertIsNone(user_input._activity(bytes(user_input._Header(0, 0, 0, 0)) + body))
        self.assertEqual(user_input._activity(bytes(user_input._Header(0, 0, 5, 0)) + body), "move")
        body[12] = 0
        body[4] = 2
        self.assertIsNone(user_input._activity(bytes(user_input._Header(0, 0, 5, 0)) + body))
        keyboard = bytes(user_input._Header(1, 0, 6, 0))
        body[6] = 65
        self.assertEqual(user_input._activity(keyboard + body), "key")
        body[6] = 27
        self.assertEqual(user_input._activity(keyboard + body), "esc-down")
        body[2] = 1
        self.assertEqual(user_input._activity(keyboard + body), "esc-up")
