"""Negative cases around the boundary between native function calls and Windows."""

from tests.support.session_frames import SRC, frame
import unittest
from dataclasses import replace
from time import monotonic
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock


from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.application.modes import native_tools
from nowtime.application import session as realtime
from nowtime.adapters.models.live.protocol import ENGINES


class NativeToolTests(unittest.TestCase):
    def setUp(self):
        self.feed = Mock()
        self.session = realtime.Session(
            realtime.Options(SRC, True, True, mic=True, native=ENGINES[0]), Mock(), lambda *_: self.feed
        )
        self.gate = native_tools.Gate(self.session)
        self.feed.latest.return_value = frame(1)
        self.addCleanup(self.session.close)

    def hub(self):
        """保留实时工具分派与票据，替换设备和网络。"""
        from nowtime.application.actions.execution import ActionFence
        from nowtime.application.modes.native import NativeHub

        owner = Mock(session=self.session, action_fence=ActionFence(), working=False, pending=None, near=False)
        hub = NativeHub.__new__(NativeHub)
        hub.c = owner
        hub.call = SimpleNamespace(s=self.session, gate=self.gate, active=True, epoch=1, suspended=False,
                                   request=None, rows={}, seen=[], wire=Mock(), cancel=Event(), closed=Event(),
                                   began=monotonic(), working_after=None)
        return hub

    def test_read_reuses_post_final_frame_on_the_existing_connection(self):
        """定稿之后采到的帧在读工具到达时已可用，无须再等下一帧。"""
        hub = self.hub()
        call = hub.call
        self.gate.arm()
        hub._caption(call, "heard_end", "点击当前复选框")
        self.feed.refresh.reset_mock()
        self.feed.latest.return_value = replace(frame(2), created=self.session.after + 0.01)
        hub._tool(call, 1, "read", native_tools.READ, {})
        call.wire.command.assert_called_once()
        kind, ident, name, data = call.wire.command.call_args.args
        self.assertEqual((kind, ident, name, data["frame"]), ("result", "read", native_tools.READ, 2))
        self.assertEqual(data["ticket"], self.gate.ticket)
        self.assertIsNotNone(self.gate.ticket)
        self.assertIsNone(call.request)
        self.feed.refresh.assert_not_called()
        hub._tool(call, 1, "read", native_tools.READ, {})
        call.wire.command.assert_called_once()

    def test_native_read_waits_for_a_frame_after_the_last_action(self):
        """已过定稿但早于执行退出的帧仍不可签发票据。"""
        hub = self.hub()
        call = hub.call
        self.gate.arm("核对刚刚调整的设置")
        hub.c.action_fence.finished_at = self.feed.latest.return_value.created
        hub._tool(call, 1, "after", native_tools.READ, {})
        self.assertEqual(call.request, ("after", native_tools.READ))
        self.feed.refresh.assert_called_once()
        call.wire.command.assert_not_called()
        fresh = replace(frame(2), created=hub.c.action_fence.finished_at + 0.01)
        self.feed.latest.return_value = fresh
        hub.tick(fresh, "逐步确认", monotonic())
        self.assertEqual(call.wire.command.call_args.args[-1]["frame"], 2)
        self.assertIsNone(call.request)
        self.assertIsNotNone(self.gate.ticket)

    def test_preview_cannot_become_an_action_read_after_final(self):
        """定稿前的在途预读不得因下一帧恰好到达就获得执行凭证。"""
        hub = self.hub()
        call = hub.call
        self.gate.arm()
        hub.c.near = True
        self.feed.latest.return_value = None
        hub._tool(call, 1, "preview", native_tools.READ, {})
        self.assertIsNotNone(call.request)
        hub.c.near = False
        hub._caption(call, "heard_end", "勾选当前项目")
        self.assertIsNone(call.request)
        self.assertNotIn("ticket", call.wire.command.call_args.args[-1])
        self.assertIsNone(self.gate.ticket)
        hub._tool(call, 1, "current", native_tools.READ, {})
        self.assertEqual(call.request, ("current", native_tools.READ))
        hub.abort()
        self.assertIsNone(call.request)
        self.assertFalse(self.gate.armed)
        self.assertNotIn("ticket", call.wire.command.call_args.args[-1])

    def test_readonly_has_no_tools(self):
        self.assertFalse(native_tools.tools(False))
        self.assertEqual([o["name"] for o in native_tools.tools(True)], ["read_window", "act_window"])
        readonly = realtime.Session(
            realtime.Options(SRC, mic=True, native=ENGINES[0]), Mock(), lambda *_: self.feed
        )
        gate = native_tools.Gate(readonly)
        gate.arm()
        with self.assertRaises(desktop.DesktopError):
            gate.observe()
        readonly.close()

    def test_modalities_require_permission(self):
        with self.assertRaises(ValueError):
            realtime.Options(replace(SRC, vision=False), mic=True, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(SRC, mic=False, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(watch.Source(monitor=55), operate=True, mic=True, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(SRC, mic=True, native=ENGINES[0], alerts=True)

    def test_voice_required_expiry_and_fence(self):
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.gate.arm("点击显示设置")
        self.session.after = monotonic() + 0.1
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.session.after = 0
        self.gate.until = 0
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.gate.arm("点击显示设置")
        self.gate.steps = 12
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()

    def test_preliminary_observation_never_grants_a_ticket(self):
        self.gate.arm()
        self.assertNotIn("ticket", self.gate.observe())
        self.gate.final_text = "点击显示设置"
        self.assertNotIn("ticket", self.gate.observe(preview=True))
        self.assertIsNone(self.gate.ticket)
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose({"type": "click", "id": 1, "ticket": ""})
        self.assertIn("ticket", self.gate.observe())

    def test_final_replaces_provisional_words_and_requires_new_observation(self):
        hub = self.hub()
        call = hub.call
        self.gate.arm()
        self.assertNotIn("ticket", self.gate.observe())
        hub._caption(call, "heard_end", "看一下就好")
        self.assertEqual(self.gate.final_text, "看一下就好")
        self.assertEqual(self.session.last_user, "看一下就好")
        before = self.session.after
        hub._caption(call, "heard_end", "看一下就好")
        self.assertEqual(self.session.after, before)
        self.feed.refresh.assert_called_once()
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.feed.latest.return_value = replace(frame(2), created=self.session.after + 0.001)
        self.assertIn("ticket", self.gate.observe())

    def test_explanation_does_not_issue_an_action_ticket(self):
        """音画定稿只要求讲解，允许读数，禁止签发操作票据。"""
        self.gate.arm("只讲解如何勾选自动换行")
        self.assertNotIn("ticket", self.gate.observe())
        self.assertIsNone(self.gate.ticket)
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose(dict(type="click", id=1, ticket="失效"))
        self.assertFalse(self.session.collaboration.book.steps)

    def test_one_fresh_observation_per_action(self):
        self.gate.arm("点击显示设置")
        old = self.gate.observe()
        self.gate.retire()
        self.gate.arm("点击显示设置")
        new = self.gate.observe()
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose({"ticket": old["ticket"], "type": "click", "id": 1})
        action = {"ticket": new["ticket"], "type": "click", "id": 1}
        step = self.gate.propose(action)
        self.assertEqual(step.action, {"type": "click", "id": 1})
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose(action)
        self.gate.executed(step.summary)
        # 本例检查重复动作，使用严格晚于提交的观察。相同时刻另测。
        self.feed.latest.return_value = replace(frame(2), created=self.session.after + 0.001)
        with self.assertRaisesRegex(desktop.DesktopError, "重复"):
            self.gate.propose(dict(action, ticket=self.gate.observe()["ticket"]))

    def test_ticket_invalid_after_gap(self):
        """内容完全相同也必须获取恢复后的新票据。"""
        self.gate.arm("点击自动换行")
        ticket = self.gate.observe()["ticket"]
        self.feed.latest.return_value = replace(frame(2), continuity=1)
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose(dict(ticket=ticket, type="click", id=1))
        new = self.gate.observe()["ticket"]
        self.assertIsNotNone(self.gate.propose(dict(ticket=new, type="click", id=1)))

    def test_closing_and_detached_targets(self):
        self.gate.arm("点击显示设置")
        f = frame(2)
        self.feed.latest.return_value = replace(f, snapshot=replace(f.snapshot, pid=SRC.pid + 1))
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.feed.latest.return_value = f
        before = self.gate.observe()
        self.session.close()
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose({"ticket": before["ticket"], "type": "click", "id": 1})
