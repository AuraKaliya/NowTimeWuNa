"""整屏短暂缺帧时保留会话，重新核对未发出的动作。"""

from nowtime.adapters.windows import monitors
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

    def setUp(self):
        """创建启用自主操作的会话。"""
        self.s = realtime.Session(realtime.Options(SOURCE, operate=True, autonomous=True), Mock())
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
