"""参照输入独立计数和定向移动的离线反例。禁止向真实窗口发送消息。"""

from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as wc

from tests.desktop.fixtures import task_host, task_window


class ReferenceMotionTests(TestCase):
    """用合成主窗和窗口过程替身检查计数来源、顺序、落点和最终核对。"""

    def setUp(self):
        """所有窗口调用均在内存中完成。"""
        self.trail = task_window.Motion()
        self.hit = self.enterContext(patch.object(task_window.gui, "ChildWindowFromPoint", return_value=101))
        self.send = self.enterContext(patch.object(task_window.gui, "SendMessage"))

    def test_only_marked_synchronous_motion_counts(self):
        """真实移动即使落在同一位置也不会增加测试计数。"""
        points = []

        def receive(hwnd, msg, wp, lp):
            """模拟参照主窗收到同线程定向消息，其间夹入未标记的系统移动。"""
            self.assertEqual((hwnd, msg, wp & 65535), (101, wc.WM_MOUSEMOVE, 0))
            points.append((lp & 65535, lp >> 16))
            self.assertFalse(self.trail.receive(0, lp))
            self.assertTrue(self.trail.receive(wp, lp))

        self.send.side_effect = receive
        for _ in range(220):
            self.trail.send(101)
        self.assertTrue(self.trail.valid)
        self.assertEqual(self.trail.moves, 220)
        self.assertGreater(len(set(points)), 40)
        self.assertTrue(all(0 < x < 18 and 0 < y < 100 for x, y in points))

    def test_loss_reorder_or_wrong_target(self):
        """发送调用成功并不表示窗口已收到相应轨迹。"""
        self.trail.send(101)
        self.assertFalse(self.trail.valid)
        self.assertEqual(self.trail.moves, 0)
        self.trail.receive(self.trail.MARK, self.send.call_args.args[-1])
        self.assertFalse(self.trail.valid)
        self.trail = task_window.Motion()
        self.send.side_effect = lambda hwnd, msg, wp, lp: self.trail.receive(wp, lp + 1)
        self.trail.send(101)
        self.assertEqual(self.trail.moves, 1)
        self.assertFalse(self.trail.valid)
        self.trail = task_window.Motion()
        self.hit.return_value = 102
        self.send.reset_mock()
        self.trail.send(101)
        self.send.assert_not_called()
        self.assertFalse(self.trail.valid)

    def test_reference_counts_are_relative_and_strict(self):
        """从监测前基线做差，漏报、错序和少字符均不得通过。"""
        probe = task_host.Sentinel(Mock(), True, Mock(), Mock())
        probe.motion = True
        probe.before = dict(blurred=0, inactive=0, sent=8, moves=5, path_ok=True)
        probe.sent = 2
        result = dict(probe.before, sent=10, moves=7)
        probe.check_events(result)
        self.assertEqual(probe.moves, 2)
        for bad in (dict(moves=6), dict(moves=8), dict(moves=None), dict(sent=9), dict(path_ok=False)):
            with self.subTest(bad=bad), self.assertRaises(task_host.Interrupted):
                probe.check_events(dict(result, **bad))

    def test_watch_opt_in(self):
        """旧任务保留纯字符指令，新模式核对配对输入。"""
        for enabled in (False, True):
            probe = task_host.Sentinel(Mock(), True, Mock(), Mock())
            self.assertFalse(probe.motion)
            probe.motion = enabled
            probe.before = dict(blurred=0, inactive=0, sent=0, moves=0, path_ok=True)
            probe.observe = Mock()
            probe.halt.is_set = Mock(side_effect=[False, True])
            probe.ref.send.return_value = dict(probe.before, sent=1, moves=int(enabled))
            probe.watch()
            self.assertIsNone(probe.error)
            probe.ref.send.assert_called_once_with("type-motion" if enabled else "type")
            self.assertEqual((probe.sent, probe.moves), (1, int(enabled)))
