"""Synthetic window groups and Win32 routing. Never access a real HWND or input device."""

from __future__ import annotations

import base64
import ctypes
import json
import unittest
from dataclasses import replace
from io import BytesIO
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from nowtime import desktop as d
from nowtime import displays, input_focus, native_tools, operations, realtime, turns, watch, workspace

NAME = "同名窗口"
FIRST = watch.Source(11, NAME, 101, False)
SECOND = watch.Source(22, NAME, 202, False)
THIRD = watch.Source(33, NAME, 303, False)
CLICK = {"type": "click", "id": 3}


def _group_source(*members):
    return replace(members[0], peers=members[1:])


def _client(src, rect, *, rgb="red", selected=False):
    left, top, right, bottom = rect
    # Both applications happen to return the same runtime IDs for their controls.
    nodes = (
        d.Control(
            50007,
            "列表项",
            "星期三",
            (left + 20, top + 30, left + 90, top + 65),
            (1, 8),
            True,
            False,
            selected=selected,
        ),
        d.Control(
            50004, "编辑框", "备注", (left + 15, top + 90, left + 170, top + 125), (1, 9), True, False
        ),
    )
    image = None
    if src.vision:
        image = d._jpeg(Image.new("RGB", (right - left, bottom - top), rgb))
    return d.Snapshot(src.hwnd, src.title, src.pid, rect, nodes, image, monotonic())


def _pair(images=False):
    a, b = replace(FIRST, vision=images), replace(SECOND, vision=images)
    return (
        _group_source(a, b),
        _client(a, (-600, -25, -199, 176)),
        _client(b, (200, 100, 401, 401), rgb="blue"),
    )


def _frame(group):
    return watch.Frame(1, group.created, True, group.image, group.text, group, group.rect, group.title)


class GroupMapping(unittest.TestCase):
    def test_repeated_control_names_use_frame_global_ids(self):
        src, a, b = _pair()
        group = workspace.combine(src, [a, b], monotonic())
        data = json.loads(group.text)
        self.assertEqual([(n["id"], n["窗口"]) for n in data["控件"]], [(1, 1), (2, 1), (3, 2), (4, 2)])
        self.assertEqual([n["标题"] for n in data["窗口列表"]], [NAME, NAME])
        self.assertIsNone(group.image)
        for ident, target in [(1, a), (3, b)]:
            local, act = displays.bind(group, dict(type="click", id=ident))
            self.assertIs(local, target)
            self.assertEqual(act, dict(type="click", id=1))
            self.assertIs(displays.materialize(group, local, act, Event()), target)
        action = dict(type="type", id=4, text="你好")
        local, act = displays.bind(group, action)
        self.assertIs(local, b)
        self.assertEqual(act, dict(type="type", id=2, text="你好"))
        self.assertEqual(action["id"], 4)
        self.assertEqual(group.controls[0].box, (20, 30, 90, 65))
        self.assertEqual(group.controls[2].box, (20, 243, 90, 278))

    def test_text_only_never_guesses_coordinates_or_focus(self):
        src, a, b = _pair()
        group = workspace.combine(src, [a, b], monotonic())
        for act in (
            {"type": "click", "x": 30, "y": 500},
            {"type": "key", "key": "left"},
            dict(type="click", id=0),
            dict(type="click", id=True),
            dict(type="click", id=1, hwnd=22),
            dict(type="click", id=5),
        ):
            with self.subTest(act=act), self.assertRaises(d.DesktopError):
                displays.bind(group, act)

    def test_preview_has_only_selected_clients_and_neutral_gaps(self):
        src, a, b = _pair(True)
        group = workspace.combine(src, [a, b], monotonic())
        self.assertEqual(group.offsets, (0, 213))
        with Image.open(BytesIO(base64.b64decode(group.image))) as pic:
            self.assertEqual(pic.size, (401, 514))
            self.assertGreater(pic.getpixel((100, 90))[0], 225)
            self.assertGreater(pic.getpixel((50, 280))[2], 225)
            self.assertLess(max(pic.getpixel((330, 300))), 85)
        with self.assertRaises(d.DesktopError):
            workspace.combine(src, [a, replace(b, image=None)], monotonic())

    def test_oversized_preview_keeps_native_client_scale(self):
        src, a, b = _pair(True)
        wide = _client(replace(FIRST, vision=True), (-2000, 5, 560, 900))
        group = workspace.combine(src, [wide, b], monotonic())
        with Image.open(BytesIO(base64.b64decode(group.image))) as pic:
            self.assertEqual(pic.width, 1440)
        self.assertEqual(group.rect, (0, 0, 2560, 1208))
        target, act = displays.bind(group, dict(type="click", x=1000, y=0))
        self.assertIs(target, wide)
        self.assertEqual(d._point(target, act), (559, 5))

    def test_scroll_and_drag_remap_both_endpoints(self):
        src, a, b = _pair(True)
        group = workspace.combine(src, [a, b], monotonic())
        for act in (
            dict(type="scroll", x=105, y=890, steps=-3),
            dict(type="drag", x=165, y=520, to_x=480, to_y=990),
        ):
            local, mapped = displays.bind(group, act)
            self.assertIs(local, b)
            self.assertIsNotNone(local.image)
            self.assertEqual(act.get("steps"), mapped.get("steps"))
            for prefix in ("", "to_") if act["type"] == "drag" else ("",):
                x, y = d._point(group, act, prefix)
                self.assertEqual(d._point(local, mapped, prefix), (x + 200, y - 213 + 100))
        local, act = displays.bind(group, dict(type="click", x=0, y=0))
        self.assertEqual(d._point(local, act), (-600, -25))

    def test_reject_white_space_cross_window_drags_and_keys(self):
        src, a, b = _pair(True)
        group = workspace.combine(src, [a, b], monotonic())
        for act in (
            dict(type="drag", x=80, y=90, to_x=80, to_y=600),
            dict(type="drag", x=80, y=600, to_x=80, to_y=90),
            dict(type="drag", x=80, y=620, to_x=900, to_y=800),
            dict(type="click", x=90, y=400),
            dict(type="click", x=900, y=780),
            dict(type="key", key="pageup"),
        ):
            with self.subTest(act=act), self.assertRaises(d.DesktopError):
                displays.bind(group, act)

    def test_identical_global_geometry_does_not_hide_target_motion_or_selection(self):
        src, a, b = _pair(True)
        old = workspace.combine(src, [a, b], monotonic())
        moved = _client(replace(SECOND, vision=True), (404, -250, 605, 51), rgb="blue")
        shifted = workspace.combine(src, [a, moved], monotonic())
        self.assertEqual(old.controls, shifted.controls)
        self.assertEqual(old.image, shifted.image)
        for action in [CLICK, dict(type="click", x=150, y=800)]:
            self.assertTrue(displays.same_binding(old, old, action))
            self.assertFalse(displays.same_binding(old, shifted, action))
        selected = replace(b, controls=(replace(b.controls[0], selected=True), b.controls[1]))
        self.assertFalse(
            displays.same_binding(old, workspace.combine(src, [a, selected], monotonic()), CLICK)
        )

    def test_reject_foreign_order_and_changed_control_bindings(self):
        src, a, b = _pair()
        # Equal geometric dimensions, same controller IDs, identical labels.
        b = replace(a, hwnd=b.hwnd, pid=b.pid)
        old = workspace.combine(src, [a, b], monotonic())
        other = workspace.combine(_group_source(SECOND, FIRST), [b, a], monotonic())
        self.assertEqual(old.text, other.text)
        self.assertFalse(displays.same_binding(old, other, CLICK))
        self.assertFalse(displays.same_binding(old, b, CLICK))
        different = replace(b, controls=(replace(b.controls[0], runtime_id=(6, 9)), b.controls[1]))
        self.assertFalse(
            displays.same_binding(old, workspace.combine(src, [a, different], monotonic()), CLICK)
        )
        self.assertFalse(displays.same_binding(old, old, dict(type="click", id=9)))

    def test_duplicate_or_missing_clients_including_followed_dialog(self):
        src, a, b = _pair()
        for members in ((a,), (a, b, a), (a, a)):
            with self.subTest(count=len(members)), self.assertRaises(d.DesktopError):
                workspace.combine(src, members, monotonic())

    def test_virtual_cursor_marks_correct_group_member(self):
        src, a, b = _pair()
        group = workspace.combine(src, [a, b], monotonic())
        c = SimpleNamespace(
            session=SimpleNamespace(options=realtime.Options(src, operate=True, autonomous=True)),
            panel=Mock(),
        )
        plan = turns.Plan(group, CLICK, d.describe(group, CLICK))
        self.assertTrue(operations.queue(c, plan, 2))
        self.assertIs(c.pending, plan)
        c.panel.show_plan.assert_not_called()
        xy, label = c.panel.virtual_cursor.call_args.args
        self.assertIn("窗口 2", label)
        x, y = group.controls[2].center
        self.assertAlmostEqual(xy[0], x / 400)
        self.assertAlmostEqual(xy[1], y / 513)


class GroupAuthorization(unittest.TestCase):
    def test_empty_mutable_peer_collection_cannot_expand_after_consent(self):
        for value in ([], {}, None):
            with self.subTest(peer=value), self.assertRaises(d.DesktopError):
                replace(FIRST, peers=value)

    def test_fixed_clients_must_match_granted_order_and_identities(self):
        src, a, b = _pair()
        for members in (
            (b, a),
            (a, replace(b, hwnd=44)),
            (a, replace(b, pid=545)),
            (replace(a, title="不同内容"), b),
        ):
            with self.subTest(members=members), self.assertRaises(d.DesktopError):
                workspace.combine(src, members, monotonic())
        unsaved = workspace.combine(src, [a, replace(b, title="* " + NAME)], monotonic())
        self.assertEqual(unsaved.clients[1].hwnd, b.hwnd)

    def test_observer_marks_replaced_identical_child_as_new_frame(self):
        src, a, b = _pair()
        src = replace(src, follow=True)
        original = workspace.combine(src, [a, b], monotonic())
        child = workspace.combine(src, [replace(a, hwnd=56, pid=543), b], monotonic())
        first = replace(_frame(original), changed=False)
        next_frame = replace(_frame(child), version=2, changed=False)
        self.assertEqual(first.text, next_frame.text)
        seen = []

        def receive(kind, value):
            seen.append((kind, value))
            if kind == "error" or len(seen) == 2:
                observer._stop.set()

        observer = watch.Watch(src, receive)
        with (
            patch.object(d, "_session"),
            patch.object(workspace, "Windows"),
            patch.object(watch, "_PERIOD", 0),
            patch.object(watch, "_sample", side_effect=[first, next_frame]),
        ):
            observer._run()
        self.assertEqual([k for k, _ in seen], ["frame", "frame"])
        self.assertTrue(all(f.changed for _, f in seen))
        self.assertEqual([f.version for f in observer.history()], [1, 2])
        observer.close()

    def test_sources_need_distinct_windows_equal_permissions_and_no_recursion(self):
        first = replace(FIRST, vision=True)
        for peer in (
            (watch.Source(monitor=5),),
            (first,),
            (SECOND,),
            (replace(SECOND, vision=True),) * 2,
            (_group_source(SECOND, THIRD),),
            (SECOND, THIRD, replace(FIRST, hwnd=809)),
            [SECOND],
        ):
            with self.subTest(peers=peer), self.assertRaises(d.DesktopError):
                replace(first, peers=peer)
        with self.assertRaises(d.DesktopError):
            watch.Source(monitor=10, peers=(first,))
        with self.assertRaises(d.DesktopError):
            _group_source(FIRST, SECOND, THIRD, replace(FIRST, hwnd=809))
        self.assertEqual(len(_group_source(FIRST, SECOND, THIRD).peers), 2)

    def test_group_grant_requires_autonomous_and_cannot_be_reused(self):
        src, a, b = _pair()
        for permissions in (
            {},
            {"operate": True},
            {"operate": True, "auto": True},
            {"autonomous": True},
            {"operate": True, "auto": True, "autonomous": True},
        ):
            with self.assertRaises(ValueError):
                realtime.Options(src, **permissions)
        group = workspace.combine(src, [a, b], monotonic())
        feed = Mock()
        feed.latest.return_value = _frame(group)
        session = realtime.Session(
            realtime.Options(src, operate=True, autonomous=True), Mock(), lambda *_: feed
        )
        self.addCleanup(session.close)
        self.assertTrue(session.owns(group))
        self.assertFalse(session.owns(a))
        self.assertFalse(session.owns(replace(group, source=_group_source(FIRST, THIRD))))
        self.assertFalse(session.owns(replace(group, source=replace(src, follow=True))))
        session.close()
        self.assertFalse(session.owns(group))
        self.assertFalse(session.same_scene(turns.Plan(group, CLICK, d.describe(group, CLICK))))
        self.assertIsNone(session.frame_for_turn(Event(), 0))
        gate = native_tools.Gate(session)
        gate.arm()
        with self.assertRaises(d.DesktopError):
            gate.observe()

    def test_native_ticket_cannot_cross_a_member_change(self):
        src, a, b = _pair()
        src = replace(src, follow=True)
        group = workspace.combine(src, [a, b], monotonic())
        feed = Mock()
        feed.latest.return_value = _frame(group)
        session = realtime.Session(
            realtime.Options(src, operate=True, autonomous=True), Mock(), lambda *_: feed
        )
        self.addCleanup(session.close)
        gate = native_tools.Gate(session)
        gate.arm()
        args = dict(CLICK, ticket=gate.observe()["ticket"])
        swapped = workspace.combine(src, [replace(a, hwnd=47, pid=551), b], monotonic())
        self.assertEqual(group.text, swapped.text)
        feed.latest.return_value = _frame(swapped)
        with self.assertRaises(d.DesktopError):
            gate.propose(args)
        feed.latest.return_value = _frame(group)
        with self.assertRaises(d.DesktopError):
            gate.propose(args)

    def test_fixed_and_following_members_sample_with_separate_roots(self):
        src, a, b = _pair()
        src = replace(src, peers=(replace(SECOND, follow=True),))
        dialog = replace(b, hwnd=84, pid=576, title="弹窗")
        api, stop = object(), Event()
        with (
            patch("nowtime.window_tree.Family") as family,
            patch.object(d, "_observe", return_value=a) as read,
            patch.object(d, "_target", side_effect=lambda h: (101, NAME) if h == 11 else (576, "弹窗")),
            patch.object(d, "_rect", side_effect=lambda h: a.rect if h == 11 else b.rect),
            patch.object(watch, "_monitor_pixels", side_effect=AssertionError("unexpected monitor")),
        ):
            family.return_value.sample.return_value = dialog
            family.return_value.resolve.return_value = (84, 576, "弹窗")
            scope = workspace.Windows(src)
            frame = watch._sample(api, src, scope, stop, version=1)
            family.assert_called_once_with(SECOND.hwnd, SECOND.pid, NAME)
            read.assert_called_once_with(api, FIRST.hwnd, False, expected=FIRST, stop=stop)
            self.assertIs(frame.snapshot.clients[1], dialog)
            self.assertIsNone(frame.image)
            family.return_value.resolve.return_value = (SECOND.hwnd, SECOND.pid, NAME)
            with self.assertRaises(d.FrameMoved):
                watch._sample(api, src, scope, stop, version=2)
            family.assert_called_once()

    def test_sampling_drops_partial_layout_on_motion_and_cancellation(self):
        src, a, b = _pair()
        scope = workspace.Windows(src)
        stop = Event()
        with (
            patch.object(d, "_observe", side_effect=(a, b)) as read,
            patch.object(d, "_target", return_value=(a.pid, a.title)),
            patch.object(d, "_rect", return_value=(1, 2, 3, 4)),
        ):
            with self.assertRaises(d.FrameMoved):
                scope.sample(None, False, stop)
            self.assertEqual(read.call_count, 2)
            stop.set()
            with self.assertRaises(d.DesktopError):
                scope.sample(None, False, stop)
            self.assertEqual(read.call_count, 2)


class RoutingTests(unittest.TestCase):
    def test_foreground_keyboard_and_mouse_capture_are_distinct(self):
        original = input_focus.Routing(100, 101, 0)
        with patch.object(d, "within", side_effect=lambda owner, h: h in (owner, 201, 202)):
            for final in (
                replace(original, foreground=200),
                replace(original, keyboard=201),
                replace(original, capture=202),
            ):
                with self.subTest(final=final), self.assertRaises(d.DesktopError):
                    input_focus.verify(original, final, 200)
            # User switching between unrelated windows must not redirect the pet.
            input_focus.verify(original, input_focus.Routing(300, 301, 302), 200)
            input_focus.verify(original, original, 200)
            active = input_focus.Routing(200, 201, 0)
            with self.assertRaises(d.DesktopError):
                input_focus.verify(active, replace(active, keyboard=202), 200)

    def test_stable_thread_info_reads_only_synthetic_handles(self):
        def read(thread, ptr):
            self.assertEqual(thread, 0)
            info = ctypes.cast(ptr, ctypes.POINTER(input_focus._Gui)).contents
            self.assertEqual(info.size, ctypes.sizeof(input_focus._Gui))
            info.active, info.focus, info.capture = 100, 101, 102
            return True

        with (
            patch.object(input_focus.gui, "GetForegroundWindow", return_value=100),
            patch.object(input_focus, "_info", side_effect=read),
        ):
            self.assertEqual(input_focus.current(), input_focus.Routing(100, 101, 102))

    def test_foreground_race_rechecks_actual_owner_and_discards_old_focus(self):
        def read(_, ptr):
            info = ctypes.cast(ptr, ctypes.POINTER(input_focus._Gui)).contents
            info.active, info.focus, info.capture = 100, 101, 102
            return True

        with (
            patch.object(input_focus.gui, "GetForegroundWindow", side_effect=[100, 200, 200]),
            patch.object(input_focus, "_info", side_effect=read),
        ):
            result = input_focus.current()
        self.assertEqual(result, input_focus.Routing(200, 0, 0))
        with self.assertRaises(d.DesktopError):
            input_focus.verify(input_focus.Routing(100, 101, 102), result, 200)

    def test_unavailable_or_racing_focus_never_reuses_stale_handle(self):
        def changed(_, ptr):
            info = ctypes.cast(ptr, ctypes.POINTER(input_focus._Gui)).contents
            info.active, info.focus, info.capture = 500, 501, 502
            return True

        with (
            patch.object(input_focus.gui, "GetForegroundWindow", return_value=100),
            patch.object(input_focus, "_info") as fetch,
        ):
            fetch.return_value = False
            self.assertEqual(input_focus.current(), input_focus.Routing(100, 0, 0))
            fetch.side_effect = changed
            result = input_focus.current()
            self.assertEqual((result.keyboard, result.capture), (0, 0))
