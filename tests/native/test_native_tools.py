"""Negative cases around the boundary between native function calls and Windows."""

from tests.support.session_frames import SRC, frame
import unittest
from dataclasses import replace
from time import monotonic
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
        from nowtime.application.modes.native import NativeHub

        owner = Mock(session=self.session)
        hub = Mock(c=owner)
        call = Mock(gate=self.gate, s=self.session, rows={}, suspended=False)
        self.gate.arm()
        self.assertNotIn("ticket", self.gate.observe())
        NativeHub._caption(hub, call, "heard_end", "看一下就好")
        self.assertEqual(self.gate.final_text, "看一下就好")
        self.assertEqual(self.session.last_user, "看一下就好")
        before = self.session.after
        NativeHub._caption(hub, call, "heard_end", "看一下就好")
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
