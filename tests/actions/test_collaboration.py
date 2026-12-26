"""只构造获准的窗口，不取用真实键盘、画面或鼠标。"""

import json
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import input_focus as focus
from nowtime.adapters.windows import watch
from nowtime.adapters.models import tool_calls
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.collaboration import recheck
from nowtime.core.actions import Plan
from nowtime.application.conversation import awareness, turns
from nowtime.application.modes import native_tools
from nowtime.application.session import Options, Session
from nowtime.core.observation import DesktopError
from tests.support.session_frames import SRC, frame


class ActivityTests(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.feed.history.return_value = ()
        self.session = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: self.feed)
        self.addCleanup(self.session.close)
        self.gate = native_tools.Gate(self.session)
        self.gate.arm()
        self.enterContext(patch.object(focus.d, "foreground_root", side_effect=lambda h: h))
        self.enterContext(patch.object(focus.d, "within", side_effect=lambda h, c: h == c))

    def observe(self, route):
        f = frame(7)
        with patch.object(focus, "current", return_value=route):
            info = focus.activity(f.snapshot)
        self.feed.latest.return_value = replace(f, snapshot=replace(f.snapshot, activity=info))
        framed, history = self.session.frame_for_turn(Event(), 0)
        content = awareness.messages(framed, history, "勾选自动换行", [], [], "act", False)[1]["content"]
        status = self.gate.observe()["协作状态"]
        self.assertEqual(json.loads(content.splitlines()[0])["协作状态"], status)
        self.assertNotIn("87654321", str(status))
        return status

    def test_same_pixels_different_activity(self):
        other = self.observe(focus.Routing(87654321, 0, 0))
        for own in (focus.Routing(5, 0, 0), focus.Routing(9, 5, 0), focus.Routing(9, 0, 5)):
            info = self.observe(own)
            self.assertNotEqual(info, other)
            self.assertIn(1, info["占用控件"])
        self.assertEqual(other["占用控件"], [])

    def test_uncertain_input_does_not_pass(self):
        with patch.object(focus, "_info", return_value=False), patch.object(
            focus.gui, "GetForegroundWindow", return_value=123
        ):
            with self.assertRaises(DesktopError):
                focus.require_background(5)
            self.assertFalse(focus.activity(frame(1).snapshot).known)

    def test_watcher_filters_focus_and_plugin_scope(self):
        received = Event()
        samples = []

        def callback(kind, data):
            """只取首帧，无真实画面。"""
            if kind == "frame" and not received.is_set():
                samples.append(data)
                received.set()

        f = frame(1)
        snap = replace(f.snapshot, controls=(replace(f.snapshot.controls[0], focused=True),))
        for authorized in (False, True):
            received.clear()
            samples.clear()
            feed = watch.Watch(SRC, callback)
            inspect = Mock(return_value=())
            if authorized:
                feed.inspect_objects(inspect)
            with (patch.object(focus.d, "_session"),
                  patch.object(focus, "track", return_value=nullcontext()),
                  patch.object(watch, "_sample", return_value=replace(f, snapshot=snap)),
                  patch.object(focus, "current", return_value=focus.Routing(5, 5, 0)) as routing):
                feed.start()
                try:
                    self.assertTrue(received.wait(2))
                finally:
                    feed.close()
                    self.assertTrue(feed.wait_closed())
                self.assertEqual(routing.called, authorized)
                self.assertEqual(inspect.called, authorized)
                data = self.session.collaboration.summary(samples[0].snapshot)
                self.assertEqual(data["窗口内有焦点的控件"], [1] if authorized else [])

    def test_group_and_display_do_not_enable_professional_discovery(self):
        group = replace(SRC, peers=(replace(SRC, hwnd=123),))
        for src in (group, watch.Source(monitor=1), replace(SRC, follow=True)):
            feed = watch.Watch(src, Mock())
            feed.inspect_objects(Mock())
            self.assertTrue(feed._observe_input)
            self.assertIsNone(feed._inspect)

    def test_equal_is_not_new(self):
        f = frame(1)
        self.feed.latest.return_value = f
        self.session.after = f.created
        with self.assertRaises(DesktopError):
            self.gate.observe()

    def test_query_requires_autonomous_and_exact_schema(self):
        f = replace(frame(1), autonomous=True)
        with patch.object(awareness, "messages", return_value=[]), patch.object(
            turns.providers, "stream", return_value=iter(['{"type":"check_activity"}'])
        ):
            post = Mock()
            turns.live(Mock(), f, (), "复查", [], [], "act", Event(), post)
            post.assert_called_with("check_activity", None)
        for raw in ('{"type":"check_activity","id":1}', '{"type":"check_activity"}'):
            with patch.object(turns.providers, "stream", return_value=iter([raw])):
                with self.assertRaises((ValueError, DesktopError)):
                    turns.live(Mock(), frame(1), (), "复查", [], [], "act", Event(), Mock())

    def test_bounded_recheck_preserves_authority(self):
        owner = Mock(session=self.session, stop=Event(), working=False, pending=None)
        owner.action_fence.released.set()
        self.assertIn("check_activity", tool_calls._tool(False, True)["function"]["parameters"]
                      ["properties"]["type"]["enum"])
        reply = tool_calls._Reply(True)
        reply.ident, reply.reason, reply.args = "query", "tool_calls", '{"type":"check_activity"}'
        self.assertEqual(reply.result(replace(frame(1), autonomous=True), []), ("check_activity", None))
        recheck(owner)
        recheck(owner)
        with self.assertRaises(DesktopError):
            recheck(owner)
        self.assertEqual(owner.analyze.call_count, 2)
        self.assertEqual(self.feed.refresh.call_count, 2)
        owner.execute.assert_not_called()

    def test_late_receipt_is_fact_only_and_local(self):
        facts = self.session.collaboration
        plan = Plan(frame(1).snapshot, {"type": "type", "text": "不可外传"}, "")
        facts.preparing(plan)
        stop = Event()
        context = ExecutionContext(plan.action_id, stop, None, collaboration=facts)
        context.commit()
        self.assertIn("可能已发出", facts.encode(plan.snapshot))
        stop.set()
        facts.finished(context.accepted(verified=True))
        self.assertNotIn("不可外传", facts.encode(plan.snapshot))
        self.assertIn("已满足", facts.encode(plan.snapshot))
        self.session.close()
        facts.finished(context.failed(ValueError()))
        self.assertEqual(facts.summary(plan.snapshot), {})

    def test_prior_takeover_expires_only_the_old_plan(self):
        snap = frame(1).snapshot
        with patch.object(focus, "current", return_value=focus.Routing(5, 0, 0)):
            active = focus.activity(snap)
        with patch.object(focus, "current", return_value=focus.Routing(6, 0, 0)):
            released = focus.activity(snap, active)
        self.assertTrue(released.blocks(5, snap.created - 1))
        self.assertFalse(released.blocks(5, snap.created + 1))
        self.assertFalse(released.blocks(6, snap.created - 1))

    def test_coordinates_and_id_cannot_repeat_the_same_toggle(self):
        snap = replace(frame(1).snapshot, image="fixture")
        numbered = Plan(snap, {"type": "click", "id": 1}, "")
        point = Plan(snap, {"type": "click", "x": 15, "y": 60}, "")
        for first, repeat in ((numbered, point), (point, numbered)):
            facts = self.session.collaboration
            facts.begin()
            facts.preparing(first)
            facts.submitted(first.action_id)
            with self.assertRaises(DesktopError):
                facts.guard(repeat)
            facts.guard(Plan(snap, {"type": "click", "x": 450, "y": 460}, ""))

    def test_only_fresh_verified_target_counts_and_old_click_cannot_return(self):
        facts = self.session.collaboration
        src = frame(1).snapshot
        plan = Plan(src, {"type": "click", "id": 1}, "显示")
        facts.preparing(plan)
        ctx = ExecutionContext(plan.action_id, Event(), None, collaboration=facts)
        ctx.commit()
        facts.finished(ctx.accepted())
        changed = replace(src, controls=(replace(src.controls[0], checked=True),))
        latest = replace(changed, created=src.created + 1)
        for rejected in (changed, replace(latest, hwnd=999),
                         replace(latest, activity=focus.Activity(True, ((5, "前台"),)))):
            self.assertIn("未核实", facts.encode(rejected))
        self.assertIn("已满足", facts.encode(latest))
        with self.assertRaises(DesktopError):
            facts.guard(replace(plan, snapshot=latest))
        facts.begin()
        facts.guard(replace(plan, snapshot=latest))
