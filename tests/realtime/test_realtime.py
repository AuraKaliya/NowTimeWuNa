"""Deterministic tests of per-share memory. No capture device or HTTP client."""

from tests.support.session_frames import NODE, RECT, SRC, frame
import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.application import session as realtime
from nowtime.application.conversation import turns


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.feed = Mock()
        self.feed.history.return_value = ()
        self.s = realtime.Session(
            realtime.Options(SRC, True, True, alerts=True), Mock(), lambda *args: self.feed
        )
        self.t = self.s.started
        self.addCleanup(self.s.close)

    def put(self, v, at, changed=True):
        current = frame(v, changed)
        self.feed.latest.return_value = current
        self.s.sample(self.t + at)
        return current

    def test_coalesced_sample_wakeup_has_no_images(self):
        """多个画面只排一个无载荷信号。取样与通知交错时下一帧仍能唤醒。"""
        self.s.start(notify_frames=True)
        for i in range(1, 12):
            self.feed.latest.return_value = frame(i)
            self.s.receive("frame", self.feed.latest.return_value)
        self.s.notify.assert_called_once_with(self.s, "sample", None)
        self.s.consume_signal()
        self.assertEqual(self.s.sample(self.t).version, 11)
        self.s.receive("gap", None)
        self.assertEqual(self.s.notify.call_count, 2)
        self.s.close()
        self.s.consume_signal()
        self.s.receive("frame", frame(12))
        self.assertEqual(self.s.notify.call_count, 2)

    def test_arrival_during_refresh_never_waits_for_next_timer(self):
        """以同步重采模拟时间窗口，不依赖机器速度。"""
        self.feed.latest.return_value = None
        def refresh():
            self.feed.latest.return_value = frame(2)
            self.s.receive("frame", self.feed.latest.return_value)
        self.feed.refresh.side_effect = refresh
        with patch.object(self.s._arrival, "wait", side_effect=lambda _: self.assertTrue(self.s._arrival.is_set())):
            self.assertEqual(self.s.frame_for_turn(threading.Event(), 0)[0].version, 2)
        self.feed.refresh.assert_called_once()
        self.s.notify.assert_not_called()

    def test_scope_and_commands(self):
        with self.assertRaises(ValueError):
            realtime.Options(watch.Source(monitor=1), operate=True)
        with self.assertRaises(ValueError):
            realtime.Options(SRC, auto=True)
        for phrase in (" 停一下！", "停。", "STOP", "暂停操作"):
            self.assertEqual(realtime.command(phrase), "hold")
        self.assertEqual(realtime.command("结束共享。"), "end")
        self.assertEqual(realtime.command("停一下，先看看左边"), "direct")

    def test_rejected_candidate_is_reference_only(self):
        plan = turns.Plan(
            frame(3).snapshot, {"type": "click", "id": 1}, "hidden coordinates #1 (12,18)"
        )
        self.s.begin("打开")
        self.s.pause(["向上滚动"], True, plan, "我来看下")
        self.s.pause(["重复记录"])
        self.assertEqual(len(self.s.dialogue), 2)
        note = self.s.dialogue[-1]["content"]
        for hint in ("向上滚动", "尚未执行", "自动换行", "部分完成", "我来看下"):
            self.assertIn(hint, note)
        self.assertNotIn("#1", note)
        self.s.begin("换一项")
        self.s.complete("可以")
        self.assertEqual(self.s.dialogue[-2]["content"], "换一项")
        self.assertFalse(self.s.interrupted)

    def test_cancelled_notification_never_consumes_the_change(self):
        baseline = self.put(1, 0)
        self.assertIsNone(self.s.notice(self.t + 1))
        self.put(2, 1)
        self.assertIsNone(self.s.notice(self.t + 1.1))
        token, _, previous = self.s.notice(self.t + 2)
        self.assertEqual(previous, (baseline,))
        self.s.begin("先看看这个")
        self.assertTrue(token.is_set())
        self.s.acknowledge(token)
        self.assertEqual(self.s.sent_change, 1)
        self.s.complete("好")
        self.put(3, 6)
        self.put(4, 7)
        self.assertIsNone(self.s.notice(self.t + 11.99))
        next_token, current, previous = self.s.notice(self.t + 12.1)
        self.assertEqual((current.version, previous[0].version), (4, 1))
        self.s.acknowledge(token)
        self.assertIs(self.s.notice_stop, next_token)
        self.s.acknowledge(next_token)
        self.assertEqual(self.s.sent_change, 4)
        self.assertIsNone(self.s.notice(self.t + 25))

    def test_continuous_changes_coalesce(self):
        self.put(1, 0)
        for n in range(2, 16):
            self.put(n, n / 5)
        token, latest, _ = self.s.notice(self.t + 3.1)
        self.assertEqual(latest.version, 15)
        self.assertIsNone(self.s.notice(self.t + 25))
        self.s.acknowledge(token)
        self.assertEqual(self.s.sent, 1)

    def test_cancel_and_close_leave_no_pending_frame_or_alert(self):
        self.put(1, 0)
        self.put(2, 1)
        token, *_ = self.s.notice(self.t + 2)
        self.s.remember("user", "old memory")
        self.s.close()
        self.assertTrue(token.is_set())
        self.assertFalse(self.s.dialogue)
        self.assertIsNone(self.s.baseline)
        self.assertIsNone(self.s.last_change)
        self.s.receive("error", "late")
        self.s.notify.assert_not_called()
        self.assertIsNone(self.s.frame_for_turn(threading.Event(), 0))

    def test_capture_after_worker_exit_even_if_release_precedes_request(self):
        fence = realtime.ActionFence()
        fence.start()
        old = frame(1)
        fence.finish()
        fresh = replace(frame(2), created=fence.finished_at + 0.01)
        self.feed.latest.side_effect = [
            replace(old, created=fence.finished_at - 0.01),
            replace(old, created=fence.finished_at),
            fresh,
        ]
        self.feed.history.return_value = (old, fresh, frame(3))
        selected, history = self.s.frame_for_turn(threading.Event(), 0, fence)
        self.assertEqual(selected, fresh)
        self.assertEqual(history, (old,))

    def test_initial_frame_on_the_final_tick_requests_a_newer_frame(self):
        """开流时的唤醒可能先于首帧，首帧若仍等于定稿时刻需要再唤醒一次。"""
        since = self.t
        first = replace(frame(1), created=since)
        second = replace(frame(2), created=since + 0.02)
        self.feed.latest.return_value = None
        samples = iter((first, second))

        def refresh():
            """只在请求新现场时交付一张合成帧。"""
            self.feed.latest.return_value = next(samples)
            self.s.receive("frame", None)

        self.feed.refresh.side_effect = refresh
        with patch.object(self.s._arrival, "wait", side_effect=lambda _: self.assertTrue(self.s._arrival.is_set())):
            chosen, _ = self.s.frame_for_turn(threading.Event(), since)
        self.assertEqual(chosen, second)
        self.assertEqual(self.feed.refresh.call_count, 2)

    def test_stale_capture_cannot_be_used(self):
        self.feed.latest.return_value = None
        self.s.sample(self.t + 3)
        self.assertTrue(self.s.stale)
        stop = threading.Event()
        stop.set()
        self.assertIsNone(self.s.frame_for_turn(stop, 0))
        self.assertIsNone(self.s.notice(self.t + 10))
        self.put(1, 4)
        self.assertFalse(self.s.stale)

    def test_stop_while_preparing_checkbox(self):
        stop = threading.Event()
        f = frame(1)
        hit = Mock()
        toggle = hit.GetCurrentPattern.return_value.QueryInterface.return_value
        toggle.CurrentToggleState = 0

        def cancel(*args, **kwargs):
            stop.set()
            return hit

        with (
            patch.object(desktop, "_session"),
            patch.object(desktop, "_UI"),
            patch.object(desktop, "_target", return_value=(SRC.pid, SRC.title)),
            patch.object(desktop, "_rect", return_value=RECT),
            patch.object(desktop.gui, "GetForegroundWindow", return_value=SRC.hwnd),
            patch.object(desktop, "_guard"),
            patch.object(desktop, "_check_hit", side_effect=cancel),
            self.assertRaisesRegex(desktop.DesktopError, "已取消"),
        ):
            desktop.execute(f.snapshot, {"type": "click", "id": 1}, stop, auto=True)
        toggle.Toggle.assert_not_called()

    def test_do_not_invert_a_checkbox_after_manual_change(self):
        f = self.put(1, 0)
        self.assertIs(json.loads(f.text)["控件"][0]["已勾选"], False)
        plan = turns.Plan(f.snapshot, {"type": "click", "id": 1}, "")
        self.assertTrue(self.s.same_scene(plan))
        changed = replace(f.snapshot, controls=(replace(NODE, checked=True),))
        self.feed.latest.return_value = replace(f, snapshot=changed)
        self.assertFalse(self.s.same_scene(plan))
        node = Mock(CurrentControlType=NODE.role, CurrentName=NODE.name)
        node.GetRuntimeId.return_value = NODE.runtime_id
        node.GetCurrentPropertyValueEx.return_value = 1
        api = Mock()
        api.ElementFromPoint.return_value = node
        with (
            patch.object(desktop, "_UI", Mock()),
            patch.object(desktop, "_check_node"),
            self.assertRaisesRegex(desktop.DesktopError, "勾选状态"),
        ):
            desktop._check_hit(api, NODE.center, NODE, exact=True)
