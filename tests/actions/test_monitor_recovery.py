"""共享短暂缺帧时保留会话，重新核对未发出的动作。"""

from tests.support.session_frames import SRC, frame
from nowtime.adapters.windows import monitors
from dataclasses import replace
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.application.modes import standard as link
from nowtime.application.actions import dispatch as operations
from nowtime.application import session as realtime

RECT = (0, 0, 160, 90)
SOURCE = watch.Source(monitor=31, interactive=True)


class RecoveryTests(unittest.TestCase):
    """只使用合成显示器和模拟界面，不读取真实桌面。"""

    source = SOURCE

    def setUp(self):
        """创建启用自主操作的会话。"""
        self.s = realtime.Session(realtime.Options(self.source, operate=True, autonomous=True), Mock())
        self.addCleanup(self.s.close)
        self.c = Mock(closing=False, deep=None, busy=True, pending=None, near=False, modal=None)
        self.c.session = self.s
        self.c.stop = threading.Event()
        self.c.generation = 8
        self.c.working = False
        self.bridge = SimpleNamespace(current=self.s, owner=self.c, fail=Mock(), listening_preview=None)

    def test_missing_then_back(self):
        """缺帧时不关闭对话，恢复后显示新的采集版本。"""
        self.s.remember("user", "合成任务")
        self.s.sampled -= 5
        link.LiveLink.tick(self.bridge)
        self.bridge.fail.assert_not_called()
        self.c.panel.wait_for_frame.assert_called_once()
        self.assertTrue(self.s.stale)
        self.s.feed._latest = watch.Frame(2, time.monotonic(), False, None, "", None, RECT)
        link.LiveLink.tick(self.bridge)
        self.assertFalse(self.s.stale)
        self.assertTrue(self.s.dialogue)
        self.c.panel.show_frame.assert_called_once()

    def test_resume_only_if_not_dispatched(self):
        """只唤醒同代、尚未提交的动作，取消后不恢复。"""
        for cancelled in (False, True):
            self.c.execute.reset_mock()
            self.c.pending = Mock()
            self.c.pending.snapshot.created = time.monotonic()
            self.s.feed._latest = None
            self.c.action_fence.released.is_set.return_value = True
            operations.execute(self.c, True)
            self.assertIsNotNone(self.c.pending)
            if cancelled:
                self.c.generation += 1
            self.s.feed._latest = watch.Frame(3 + int(cancelled), time.monotonic(), False, None, "", None, RECT)
            link.LiveLink.tick(self.bridge)
            link.LiveLink.tick(self.bridge)
            self.assertEqual(self.c.execute.call_count, int(not cancelled))
            self.assertIsNone(self.s.deferred)

    def test_single_worker_outlives_timeout(self):
        """采集线程遇到变化持续重试，超过一次看门狗期限后仍可发布新帧。"""
        gate = threading.Event()

        def sample(*args):
            """模拟窗口持续变化，收到放行信号后返回同一显示器。"""
            if not gate.is_set():
                raise desktop.FrameMoved()
            return watch.Frame(args[-1], time.monotonic(), False, None, "", None, RECT)

        with (
            patch.object(desktop, "_session"),
            patch.object(watch, "_TIMEOUT", 0.04),
            patch.object(monitors, "monitor", return_value=(RECT, "合成显示器")),
            patch.object(watch, "_sample", side_effect=sample),
        ):
            self.s.start()
            try:
                time.sleep(0.35)
                self.assertFalse(self.s.feed._stop.is_set())
                gate.set()
                until = time.monotonic() + 2
                while not self.s.feed.latest() and time.monotonic() < until:
                    time.sleep(0.01)
                self.assertIsNotNone(self.s.feed.latest())
                self.s.notify.assert_not_called()
            finally:
                self.s.close()
                self.assertTrue(self.s.feed.wait_closed())

    def test_new_instruction_cancels_wait(self):
        """等待期间取消可退出，不再使用历史截图。"""
        stop = threading.Event()
        stop.set()
        self.assertIsNone(self.s.frame_for_turn(stop, 0))


class WindowRecoveryTests(unittest.TestCase):
    """固定窗口与整屏共用恢复约束，临时不可见时禁止退回旧观察。"""

    source = SRC
    setUp = RecoveryTests.setUp

    def pause(self):
        """模拟窗口检测到敏感内容但没有可信遮挡范围。"""
        with self.s.feed._lock:
            self.s.feed._pause("隐私保护中，等待安全画面")

    def test_pause_before_timeout_then_new_baseline(self):
        """第一拍即退掉旧帧、示范和分析，下一帧不与空档之前比较。"""
        self.s.remember("user", "继续核对")
        self.s.feed._latest = frame(1)
        link.LiveLink.tick(self.bridge)
        self.s.notice_stop = token = threading.Event()
        self.s.in_flight = self.s.baseline
        self.s.lesson = Mock(last=time.monotonic())
        self.pause()
        link.LiveLink.tick(self.bridge)
        self.assertTrue(self.s.stale)
        self.assertTrue(token.is_set())
        self.assertIsNone(self.s.baseline)
        self.assertIsNone(self.s.lesson)
        self.c.panel.wait_for_frame.assert_called_with(self.s.feed.wait_reason)
        self.s.sampled -= 12
        link.LiveLink.tick(self.bridge)
        self.bridge.fail.assert_not_called()
        self.s.feed._reason = ""
        self.s.feed._latest = replace(frame(2), continuity=1)
        link.LiveLink.tick(self.bridge)
        self.assertFalse(self.s.stale)
        self.assertEqual(self.s.baseline.version, 2)
        self.assertEqual(self.s.dialogue[0]["content"], "继续核对")
        self.assertEqual(self.c.panel.show_frame.call_count, 2)

    def test_recovery_between_ticks(self):
        """界面错过短暂断点时也不能复用旧历史、指针和预判。"""
        from nowtime.application.conversation.interaction import same_view
        self.s.feed._latest = old = frame(1)
        link.LiveLink.tick(self.bridge)
        self.s.feed._latest = new = replace(frame(2), continuity=1)
        self.s.feed._changes.append(old)
        self.s.visual_mark = Mock()
        link.LiveLink.tick(self.bridge)
        self.assertEqual(self.s.baseline.version, 2)
        self.assertIsNone(self.s.visual_mark)
        self.assertFalse(same_view(old, new))
        self.assertEqual(self.s.frame_for_turn(self.c.stop, 0)[1], ())

    def test_new_work_only_after_recovery(self):
        """固定窗口也可恢复未发出的操作，但不能绕过停止、过期或改口。"""
        for reason in ("超时", "改口", "停止", "有效"):
            self.c.execute.reset_mock()
            self.c.stop.clear()
            self.pause()
            self.c.pending = Mock()
            self.c.pending.snapshot.created = time.monotonic() - (65 if reason == "超时" else 0)
            operations.execute(self.c, True)
            self.assertIsNotNone(self.s.deferred)
            if reason == "改口":
                self.c.generation += 1
            if reason == "停止":
                self.c.stop.set()
            self.s.feed._reason = ""
            self.s.feed._latest = frame(self.s.latest_version+1)
            link.LiveLink.tick(self.bridge)
            link.LiveLink.tick(self.bridge)
            self.assertEqual(self.c.execute.call_count, int(reason == "有效"))
            self.assertIsNone(self.s.deferred)

    def test_notice_cannot_cross_a_gap_before_the_next_ui_tick(self):
        """提醒已返回但还没展示时，采集器的断点应立即生效。"""
        self.s.feed._latest = frame(1)
        link.LiveLink.tick(self.bridge)
        self.s.notice_stop = token = threading.Event()
        self.s.in_flight = self.s.baseline
        self.s.feed._latest = replace(frame(2), continuity=1)
        self.c.busy = False
        link.LiveLink.deliver(self.bridge, self.s, "alert", (token, "上一段的提示"))
        self.c.panel.add.assert_not_called()
        self.assertTrue(token.is_set())

    def test_gap_wait_is_cancellable(self):
        """短暂挂起不触发单窗普通采样超时，停止信号仍优先。"""
        self.pause()
        stop = Mock()
        stop.is_set.side_effect = (False, True)
        with patch.object(realtime, "monotonic", side_effect=(1., 10., 10.)):
            self.assertIsNone(self.s.frame_for_turn(stop, 0))
