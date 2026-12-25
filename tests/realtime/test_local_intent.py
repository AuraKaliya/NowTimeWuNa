"""Only synthetic UIA data. No input, devices, screenshots or model calls."""

import unittest
from dataclasses import replace
from time import monotonic
from unittest.mock import Mock

from nowtime.adapters.windows import foreground as desktop, displays, watch, workspace
from nowtime.application.conversation import local_intent, turns
from nowtime.application import session as realtime

SRC = watch.Source(8, "fixture", 18, vision=False)
RECT = (-400, 20, 1, 221)
BOX = desktop.Control(50002, "复选框", "自动换行", (-220, 110, -180, 130), (3,), True, False, False)
OTHER = replace(BOX, name="显示行号", runtime_id=(5,), box=(-350, 40, -310, 70))
LABEL = replace(OTHER, role=50020, kind="文本", name=BOX.name, checked=None)


def snapshot(*nodes, source=SRC, age=0.3):
    return desktop.Snapshot(source.hwnd, source.title, source.pid, RECT, nodes, None, monotonic() - age)


def frame(snap, version=1):
    return watch.Frame(version, snap.created, True, None, snap.text, snap, snap.rect, snap.title)


def request(words, snap):
    return local_intent.resolve(words, frame(snap), operate=True, final=True)


class IntentTests(unittest.TestCase):
    def test_point_to_exact_control_across_negative_desktop_coordinates(self):
        for phrase in ("请标出自动换行。", "自动换行在哪里？", "帮我指出「自动换行」", "圈出自动换行"):
            with self.subTest(phrase=phrase):
                self.assertEqual(local_intent.target_name(phrase), BOX.name)
                self.assertIn(BOX.name, request(phrase, snapshot(BOX)).text)
                hit = request(phrase, snapshot(BOX, OTHER))
                self.assertEqual(hit.position, (0.5, 0.5))
                self.assertIn("中", hit.text)
                self.assertIsNone(hit.plan)
        self.assertIsNone(request("标出自动", snapshot(BOX)))
        self.assertIsNone(local_intent.resolve("指出自动换行", None))
        self.assertIsNone(
            local_intent.resolve("指出自动换行", replace(frame(snapshot(BOX)), snapshot=None))
        )
        self.assertEqual(local_intent.target_name("勾选自动换行"), "")

    def test_status_and_noop_do_not_toggle_a_mirror_label(self):
        checked = snapshot(LABEL, replace(BOX, checked=True))
        for phrase in ("自动换行勾选了吗？", "自动换行是否已选中", "是否勾选自动换行", "勾选自动换行"):
            hit = request(phrase, checked)
            self.assertIsNone(hit.plan)
            self.assertIn("已勾选", hit.text)
        for phrase in ("取消勾选自动换行", "自动换行打开了吗"):
            hit = request(phrase, snapshot(BOX))
            self.assertIsNone(hit.plan)
            self.assertIn("未勾选", hit.text)

    def test_read_only_and_partial_are_never_executable(self):
        for opts in (
            {},
            {"final": True},
            {"operate": True},
            {"operate": True, "final": False},
            {"operate": "false", "final": True},
            {"operate": True, "final": "false"},
        ):
            hit = local_intent.resolve("勾选自动换行", frame(snapshot(BOX)), **opts)
            self.assertIsNone(hit.plan)
            self.assertIsNotNone(hit.position)

    def test_exactly_one_verified_safe_checkbox_passes_normal_policy(self):
        snap = snapshot(OTHER, BOX)
        feed = Mock()
        feed.latest.return_value = frame(snap)
        s = realtime.Session(realtime.Options(SRC, operate=True), Mock(), lambda *_: feed)
        self.addCleanup(s.close)
        for phrase in (
            "勾选自动换行",
            "请 选 中 自 动 换 行",
            "请把自动换行勾上",
            "帮我勾选“自动换行”",
        ):
            plan = request(phrase, snap).plan
            self.assertIsInstance(plan, turns.Plan)
            self.assertIs(plan.snapshot, snap)
            self.assertEqual(plan.action, {"type": "click", "id": 2})
            self.assertEqual(plan.summary, desktop.describe(snap, plan.action))
            self.assertTrue(desktop.auto_allowed(snap, plan.action))
            self.assertTrue(s.same_scene(plan))
        feed.latest.return_value = frame(snapshot(OTHER, replace(BOX, checked=True)), 2)
        self.assertFalse(s.same_scene(plan))

    def test_ineligible_and_untrusted_targets_never_produce_plans(self):
        for node in (
            replace(BOX, enabled=False),
            replace(BOX, blocked=True),
            replace(BOX, runtime_id=()),
            replace(BOX, role=50000),
            replace(BOX, name="允许访问"),
            replace(BOX, name="接受条款"),
            replace(BOX, checked=None),
            replace(BOX, checked=0),
            replace(BOX, box=(1, 1, 6, 6)),
        ):
            with self.subTest(node=node):
                hit = request("勾选" + node.name, snapshot(node))
                self.assertFalse(hit and hit.plan)
        for snap in (snapshot(BOX, replace(BOX, enabled=False)), snapshot(BOX, age=4.0)):
            hit = request("勾选自动换行", snap)
            self.assertFalse(hit and hit.plan)
        hit = request("标出自动换行", snapshot(BOX, LABEL))
        self.assertIsNone(hit.position)
        self.assertIsNone(hit.plan)

    def test_negation_question_compound_and_correction_never_become_actions(self):
        for phrase in (
            "别勾选自动换行",
            "不要取消勾选自动换行",
            "勾选自动换行？",
            "能勾选自动换行吗",
            "勾选自动换行，等等，只标出来",
            "勾选自动换行并选中显示行号",
            "勾选自动换行\n停止",
            "不要勾选自动换行，只指出位置",
            "如何勾选自动换行",
            "取消",
            "选中",
        ):
            with self.subTest(phrase=phrase):
                hit = request(phrase, snapshot(BOX, OTHER))
                self.assertFalse(hit and hit.plan)

    def test_explicit_denial_and_question_do_not_fall_through_to_a_tool_request(self):
        for words in (
            "别勾选自动换行",
            "请不要取消勾选自动换行",
            "勾选自动换行？",
            "请问自动换行勾选了吗？",
        ):
            with self.subTest(words=words):
                hit = request(words, snapshot(BOX))
                self.assertIsNotNone(hit)
                self.assertIsNone(hit.plan)
                self.assertEqual(local_intent.target_name(words), "")

    def test_correction_can_only_point_at_a_name_in_the_same_utterance(self):
        for words in (
            "勾选自动换行……等等，只标出来。",
            "勾选自动换行等等只标出来",
            "不要勾选自动换行，只指出位置。",
            "等一下，只标出自动换行！",
            "只标出自动换行",
        ):
            with self.subTest(words=words):
                self.assertEqual(local_intent.target_name(words), BOX.name)
                hit = request(words, snapshot(BOX))
                self.assertIsNone(hit.plan)
                self.assertEqual(hit.position, (0.5, 0.5))
        self.assertIsNone(request("等等，只标出来。", snapshot(BOX)))

    def test_readback_binds_by_window_and_runtime_id_not_old_index(self):
        hit = request("勾选自动换行", snapshot(BOX))
        after = monotonic() - 0.2
        checked = replace(BOX, checked=True)
        fresh = frame(snapshot(LABEL, checked, age=0.1), 2)
        self.assertIn("已勾选", hit.verify(fresh, after=after))
        for wrong in (None, replace(fresh, version=1), replace(fresh, created=after)):
            self.assertIn("未能确认", hit.verify(wrong, after=after))
        for nodes in (
            (BOX,),
            (checked, checked),
            (replace(checked, runtime_id=(84,)),),
            (replace(checked, checked=None),),
            (LABEL,),
            (),
        ):
            wrong = frame(snapshot(*nodes, age=0.1), 2)
            self.assertIn("未能确认", hit.verify(wrong, after=after))
        for field in ({"pid": 8}, {"hwnd": 9}, {"title": "other"}, {"created": after}):
            wrong = replace(fresh, snapshot=replace(fresh.snapshot, **field))
            self.assertIn("未能确认", hit.verify(wrong, after=after))
        clear = request("取消勾选自动换行", snapshot(checked))
        self.assertIn("未勾选", clear.verify(frame(snapshot(BOX, age=0.1), 2), after=after))

    def test_receipt_cannot_follow_a_mutated_action_dict(self):
        hit = request("勾选自动换行", snapshot(BOX, OTHER))
        after = monotonic() - 0.2
        with self.assertRaises(TypeError):
            hit.plan.action["id"] = 2
        wrong = frame(snapshot(BOX, replace(OTHER, checked=True), age=0.1), 2)
        self.assertIn("未能确认", hit.verify(wrong, after=after))

    def test_group_does_not_rebind_to_similarly_named_checkbox_in_another_window(self):
        peer = watch.Source(9, "peer", 21, vision=False)
        source = replace(SRC, peers=(peer,))

        def group(first, second, age):
            return workspace.combine(
                source,
                [snapshot(first, age=age), snapshot(second, source=peer, age=age)],
                monotonic() - age,
            )

        snap = group(OTHER, BOX, 0.3)
        hit = request("勾选自动换行", snap)
        bound, action = displays.bind(hit.plan.snapshot, hit.plan.action)
        self.assertEqual((bound.hwnd, action["id"]), (peer.hwnd, 1))
        self.assertGreater(hit.position[1], 0.5)
        after = monotonic() - 0.2
        checked = replace(BOX, checked=True)
        self.assertIn("已勾选", hit.verify(frame(group(OTHER, checked, 0.1), 2), after=after))
        self.assertIn("未能确认", hit.verify(frame(group(checked, OTHER, 0.1), 2), after=after))
        self.assertIsNone(request("勾选自动换行", group(BOX, BOX, 0.2)).plan)
        misbound = replace(snap, owners=((1, 0), (0, 0)))
        self.assertIsNone(request("勾选自动换行", misbound).plan)

    def test_screen_rechecks_visibility_and_owner_even_for_read_only_markers(self):
        def display(node, age, mask):
            window = snapshot(node, age=age)
            return displays.Screen(
                0,
                "display",
                0,
                RECT,
                (node,),
                None,
                window.created,
                999,
                (displays.Region(RECT, window),),
                ((0, 0),),
                bytes([mask]) * (201 * 51),
            )

        old = display(BOX, 0.3, 0)
        end = monotonic() - 0.2
        hit = request("勾选自动换行", old)
        self.assertIsInstance(hit.plan, turns.Plan)
        fresh = display(replace(BOX, checked=True), 0.1, 0)
        self.assertIn("已勾选", hit.verify(frame(fresh, 2), after=end))
        changed = replace(fresh, monitor=555)
        self.assertIn("未能确认", hit.verify(frame(changed, 2), after=end))
        masked = display(BOX, 0.1, 255)
        self.assertIsNone(request("勾选自动换行", masked).plan)
        self.assertIsNone(request("指出自动换行", masked).position)

    def test_checkbox_state_must_come_from_current_ui_not_echoes_or_button_labels(self):
        for node in (LABEL, replace(BOX, role=50000, kind="按钮")):
            hit = request("勾选自动换行", snapshot(node))
            self.assertIsNotNone(hit)
            self.assertIsNone(hit.plan)
            self.assertIsNone(hit.position)
        # Explorer selection belongs to the existing tool path.
        self.assertIsNone(request("选中星期三", snapshot(replace(BOX, role=50007, name="星期三"))))
