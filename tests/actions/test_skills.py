"""用实际会话、临时偏好、插件能力、命令绑定和动作账本覆盖可复用技能。"""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.settings import Settings
from nowtime.application import coordination
from nowtime.application.actions import dispatch
from nowtime.application.ports.actions import ActionResult
from nowtime.application.session import ActionFence, Options, Session
from nowtime.application.skills import library, requests, review, run
from nowtime.core.observation import Activity, DesktopError
from tests.apps.test_modeling import scene
from tests.support.session_frames import SRC


class Workflows(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.s = Session(Options(SRC, autonomous=True, operate=True), Mock(), lambda *_: self.feed)
        self.addCleanup(self.s.close)
        self.base = self.feed.latest.return_value = scene()
        self.original = self.base.snapshot.capabilities[0]
        self.c = c = Mock(session=self.s, cfg=Settings(), stop=Event(), busy=False, closing=False, pending=None,
                          steps=[], near=False, modal=None, working=False, deep=None, generation=2, listening=True,
                          action_fence=ActionFence(), reply=None, input_hidden=False)
        c.prefs_path = Path(self.enterContext(TemporaryDirectory())) / "preferences.json"
        c.native.call = None
        c.commands.generation = 1
        c.on_message.side_effect = lambda *args: coordination.on_message(c, *args)
        c.work.side_effect = lambda func, **_: func(c.stop, lambda k,v: c.on_message(c.generation, k, v))
        c.cancel.side_effect = lambda: coordination.cancel(c)
        self.enterContext(patch.object(coordination, "schedule"))
        self.read = self.remember("检查 Blender 视口")
        self.build = self.remember("建圆柱体，半径3厘米，高5厘米")
        self.skill = library.Skill("雕塑基座", (self.read, self.build))

    def remember(self, words):
        plan = self.s.resolve_local(self.base, words)
        status = "已受理" if plan.action["type"] in self.original.writes else "未发出"
        return self.s.skill_history.record(plan, ActionResult(plan.action_id, status, "已满足", "隐私原话"))

    def test_versions_and_local_search(self):
        self.assertEqual(self.s.skill_history.steps, self.skill.steps)
        saved = library.change(self.c, None, self.skill)
        with self.assertRaises(DesktopError):
            library.change(self.c, None, self.skill)
        other = library.change(self.c, None, replace(saved, name="穹顶底座"))
        cfg = Settings.load(self.c.prefs_path)
        self.assertEqual(library.search(cfg,"再做一个穹顶底座")[0], other)
        self.assertEqual(len(library.search(cfg, "圆柱")), 2)
        self.assertNotIn(self.original.identity, str(cfg.skills))
        self.assertNotIn("隐私", str(cfg.skills))
        newer = library.change(self.c, saved, replace(saved, name="新底座"))
        self.assertEqual(newer.revision, 2)
        with self.assertRaises(DesktopError):
            library.change(self.c, saved, None)
        with patch.object(library.settings, "save", side_effect=OSError()):
            with self.assertRaises(DesktopError):
                library.change(self.c, newer, None)
        self.assertIn(newer, library.search(self.c.cfg))
        library.change(self.c, newer, None)
        self.assertEqual(library.search(self.c.cfg), (other,))

    def test_preview_and_negation(self):
        s = library.change(self.c, None, self.skill)
        requests.handle(self.c, "再做一个同款，高度换成8厘米，原来的别动")
        recent, proposed, _ = self.c.open_skills.call_args.args[0]
        self.assertEqual(recent.steps, (self.build,))
        self.assertEqual(proposed.steps[0].action["height"], 8.)
        query = "照上次的雕塑基座再做一个，高度换成8厘米，原来的别动"
        self.assertTrue(requests.handle(self.c, query))
        first, preview, _ = self.c.open_skills.call_args.args[0]
        self.assertEqual(first, s)
        self.assertEqual(preview.steps[1].action["height"], 8.)
        self.assertEqual(s.steps[1].action["height"], 5.)
        self.c.open_skills.reset_mock()
        for sentence in ("先别建同款", "如何使用技能雕塑基座？", "照上次，只告诉我步骤", "按上次改原来的"):
            requests.handle(self.c,sentence)
            self.assertIsNone(self.s.skill_run)
        self.c.open_skills.assert_not_called()

    def test_changed_spoken_size_is_only_a_suggestion(self):
        saved = library.change(self.c, None, self.skill)
        for words, value in (("照上次的雕塑基座，高八厘米，不，改为六厘米", 6),
                             ("沿用雕塑基座，高度换成十二点五厘米", 12.5),
                             ("复用雕塑基座，高度换成两厘米", 2)):
            self.assertTrue(requests.handle(self.c, words))
            old, variant, original = self.c.open_skills.call_args.args[0]
            self.assertEqual(old, saved)
            self.assertEqual(original, words)
            self.assertEqual(variant.steps[-1].action["height"], value)
            self.assertEqual(variant.origin, "编辑")
            self.assertIsNone(self.s.skill_run)
        self.assertEqual(library.search(self.c.cfg), (saved,))
        self.assertFalse(requests.handle(self.c, "沿用这个表达写个故事"))
        self.c.open_skills.reset_mock()
        self.assertTrue(requests.handle(self.c, "查找技能 山脊"))
        self.assertIn("没有找到", self.c.panel.add.call_args.args[0])
        self.c.open_skills.assert_not_called()

    def test_reuse_with_unit_changes_and_multiple_fields(self):
        changed = self.skill.adjust(self.base.snapshot, "高度改为80毫米，直径10厘米")
        self.assertEqual(changed.steps[1].action["height"], 8)
        self.assertEqual(changed.steps[1].action["radius"], 5)
        for text in ("高0", "执行脚本", "高度8，高度7", "顶点数3.5", "边长4"):
            with self.assertRaises(DesktopError):
                self.skill.adjust(self.base.snapshot, text)
        for f in (scene(scale=1),scene(version=[5,3]),scene(ready=False)):
            with self.assertRaises(DesktopError):
                self.skill.match(f.snapshot)

    def test_uncertain_action_breaks_history(self):
        self.assertEqual(self.s.skill_history.steps, self.skill.steps)
        self.s.pause([], uncertain=True)
        self.remember("检查 Blender 视口")
        self.assertEqual(self.s.skill_history.steps, (self.read,))

    def test_bad_data(self):
        rows = [None, {}, dict(self.skill.export(), command="script"), dict(self.skill.export(), origin=[]),
                dict(self.skill.export(), steps=[["fake"]]), dict(self.skill.export(), name="bad/path"),
                dict(self.skill.export(), steps=self.skill.export()["steps"]*8)]
        self.c.cfg.skills = rows
        self.assertFalse(library.search(self.c.cfg))

    def test_sequence_uses_fresh_frame_and_verified_receipts(self):
        plugin = self.build.plugin()

        def act(snap, cap, action, context):
            context.before_write()
            return context.accepted("目标尺寸已核实",verified=True)

        with (patch.object(plugin, "apply", side_effect=lambda s,c,a,ctx:ctx.accepted("模式",verified=True)),
              patch.object(plugin, "apply_local",side_effect=act) as write):
            run.start(self.c,self.skill,self.original,"运行技能雕塑基座")
            first = self.c.pending
            dispatch.execute(self.c, True)
            self.assertIsNone(self.c.pending)
            run.advance(self.c, monotonic())
            write.assert_not_called()
            at = self.s.after + .01
            self.feed.latest.return_value = replace(self.base,created=at,snapshot=replace(self.base.snapshot,created=at))
            run.advance(self.c,monotonic())
            self.assertNotEqual(self.c.pending.action_id, first.action_id)
            dispatch.execute(self.c, True)
            write.assert_called_once()
            self.assertIsNone(self.s.skill_run)
            self.assertIn("均已核实",self.c.panel.add.call_args.args[0])
            self.assertFalse(self.s.collaboration.book.pending)

    def test_takeover_before_next_step_and_no_blind_replay(self):
        run.start(self.c,self.skill,self.original,"运行技能雕塑基座")
        task = self.s.skill_run
        with self.assertRaises(DesktopError):
            task.validate(self.s, scene(identity="c"*24).snapshot)
        with self.assertRaises(DesktopError):
            task.validate(self.s, replace(self.base.snapshot,activity=Activity(False)))
        item = self.c.pending
        with self.assertRaises(DesktopError):
            task.accept(item, ActionResult(item.action_id,"可能已发出","未核实"))
        with self.assertRaises(DesktopError):
            task.next_plan(self.s,self.base.snapshot)
        self.c.cancel()
        self.assertIsNone(self.s.skill_run)

    def test_unadapted_window_from_menu_to_persisted_replay(self):
        from nowtime.application.actions import worklist
        from nowtime.application.skills import teaching
        from tests.actions.test_software import palette

        self.feed.latest.return_value = palette()
        coordination.quick(self.c, self.s.collaboration, "我来教你")
        self.feed.latest.return_value = palette(2, 78)
        teaching.tick(self.c, self.feed.latest.return_value)
        self.feed.latest.return_value = palette(3, 78, True)
        coordination.quick(self.c, self.s.collaboration, "结束示范")
        item = self.c.open_skills.call_args.args[0][0]
        saved = library.change(self.c, None, replace(item, name="素描参数"))
        self.c.cfg = Settings.load(self.c.prefs_path)
        self.c.open_skills.reset_mock()
        self.feed.latest.return_value = f = palette(4, fresh=True)
        self.assertTrue(requests.handle(self.c, "运行技能素描参数"))
        self.assertIsNone(self.c.pending)
        s = self.c.open_skills.call_args.args[0][0]
        self.assertEqual(s, saved)
        issued = []

        def apply(snap, action, *, stop):
            """替代系统写入，保留调度、权限和提交前校验。"""
            stop.before_write()
            issued.append((snap.controls[action["id"]-1].name, action["type"]))
            return True

        with patch("nowtime.adapters.windows.handler.background.execute", side_effect=apply):
            run.start(self.c, s, s.match(f.snapshot), "运行本次")
            task = self.s.worklist
            for i in (5, 6):
                self.assertIsNotNone(self.c.pending, task.status())
                dispatch.execute(self.c, True)
                self.assertFalse(task.complete)
                sample = palette(i, 78, i == 6, fresh=True)
                at = self.s.after + .01
                self.feed.latest.return_value = g = replace(sample, created=at, snapshot=replace(sample.snapshot, created=at))
                worklist.advance(self.c, g, monotonic())
        self.assertEqual(issued, [("涟漪强度", "set_range"), ("自动换行", "set_checked")])
        self.assertTrue(task.complete)
        self.assertIsNone(self.s.worklist)
        rows = review.history(Settings.load(self.c.prefs_path), s)
        self.assertEqual([(row["state"], row["done"]) for row in rows], [("已核实", 2)])

    def test_rank_units_opposites_and_ties_independent_of_library_order(self):
        low = self.remember("建圆柱体，半径1厘米，高2厘米")
        one = library.Skill("灯杆", (self.build,))
        two = library.Skill("垫脚", (low,))
        for a, b in ((one, two), (two, one)):
            self.c.cfg.skills = [a.export(), b.export()]
            for query, best in (("新建直径两厘米高二厘米的圆柱", two),
                                ("新建直径60毫米、高五厘米的圆柱", one), ("照上次灯杆，高度2厘米", one)):
                self.assertEqual(library.search(self.c.cfg, query, "Blender")[0], best)
            self.assertEqual(library.search(self.c.cfg, "改一下原来的圆柱，别建新的"), ())
            self.assertFalse(requests.suggest(self.c, "照上次改一下原来的圆柱，别建新的", self.base.snapshot))
            self.assertTrue(requests.handle(self.c, "照上次做个圆柱"))
            self.c.open_skills.assert_not_called()
            self.assertIn("相近方案", self.c.panel.add.call_args.args[0])

    def test_combined_run_matches_previous_product(self):
        steps = library.combine(library.Skill("新增", (self.build,)), library.Skill("回读", (self.read,)))
        self.assertEqual(steps.origin, "组合")
        self.assertEqual(library.decode(steps.export()), steps)
        task = self.s.skill_run = run.Run(steps, self.original, self.base.created, monotonic()+2)
        item = task.next_plan(self.s, self.base.snapshot)
        task.accept(item, ActionResult(item.action_id, "已受理", "已满足"))
        for receipt in (None, dict(id="d"*32, uid=4, current=True), dict(id=item.action_id, uid=4, current=False)):
            with self.assertRaises(DesktopError):
                task.next_plan(self.s, scene(revision=self.original.revision+1, result=receipt).snapshot)
        after = scene(revision=self.original.revision+1, result=dict(id=item.action_id, uid=4, current=True))
        second = task.next_plan(self.s, after.snapshot)
        self.assertEqual(second.action, self.read.action)
        self.assertTrue(task.accept(second, ActionResult(second.action_id, "未发出", "已满足")))
        for other in (library.Skill("单位", (replace(self.read, scale=1.),)),
                      library.Skill("过长", (self.read,)*8)):
            with self.assertRaises(DesktopError):
                library.combine(steps, other)

    def test_versions_rollback_rename_delete_and_atomic_failure(self):
        first = library.change(self.c, None, self.skill)
        other = library.change(self.c, None, replace(self.skill, name="无关技能"))
        changed = replace(first.adjust(self.base.snapshot, "高12厘米"), name="新名字", origin="编辑")
        second = library.change(self.c, first, changed)
        self.assertEqual(list(library.versions(Settings.load(self.c.prefs_path), second)), [first])
        with self.assertRaises(DesktopError):
            library.rollback(self.c.cfg, second, other)
        draft = library.rollback(self.c.cfg, second, first)
        self.assertEqual(draft.name, second.name)
        with patch.object(library.settings, "save", side_effect=OSError()), self.assertRaises(DesktopError):
            library.change(self.c, second, draft)
        self.assertEqual(list(library.versions(self.c.cfg, second)), [first])
        restored = library.change(self.c, second, draft)
        self.assertEqual((restored.revision, restored.steps), (3, first.steps))
        for _ in range(6):
            restored = library.change(self.c, restored, restored)
        self.assertEqual([s.revision for s in library.versions(self.c.cfg, restored)], [8,7,6,5,4])
        self.assertEqual(restored.origin, "编辑")
        library.change(self.c, restored, None)
        self.assertEqual(self.c.cfg.skill_versions, [])
        self.assertEqual(library.search(self.c.cfg), (other,))

    def test_exact_revision_and_late_cancel(self):
        saved = library.change(self.c, None, self.skill)
        run.start(self.c, saved, self.original, "私有原话")
        token = self.c.generation
        self.assertIsNotNone(self.s.skill_trial)
        self.c.cancel()
        self.c.on_message(token, "result", "迟到的成功消息")
        self.c.cancel()
        self.assertEqual([r["state"] for r in review.history(self.c.cfg, saved)], ["已中断"])
        revised = saved.adjust(self.base.snapshot, "高度8厘米")
        run.start(self.c, revised, self.original, "仅这一次")
        self.assertIsNone(self.s.skill_trial)
        self.c.cancel()
        new = library.change(self.c, saved, revised)
        self.assertFalse(review.history(self.c.cfg, new))
        self.assertEqual(len(review.history(self.c.cfg, saved)), 1)
        self.assertNotIn("私有原话", self.c.prefs_path.read_text("utf-8"))
        library.change(self.c, new, None)
        self.assertEqual(self.c.cfg.skill_results, [])

    def test_verified_and_incomplete_trial_and_no_duplicates(self):
        saved = library.change(self.c, None, library.Skill("查看模式", (self.read,)))
        plugin = self.read.plugin()
        with patch.object(plugin, "apply", side_effect=lambda s,c,a,ctx:ctx.accepted("模式",verified=True)):
            run.start(self.c, saved, self.original, "查看模式")
            dispatch.execute(self.c, True)
        self.assertIn("已核实 1/1", review.summary(self.c.cfg, saved))
        at = self.c.action_fence.finished_at + .01
        self.feed.latest.return_value = replace(self.base, created=at, snapshot=replace(self.base.snapshot, created=at))
        run.start(self.c, saved, self.original, "查看模式")
        self.c.on_message(self.c.generation, "result", "未核实的文字")
        self.assertIn("已核实 1/2", review.summary(self.c.cfg, saved))
        self.assertIn("第 1 步", review.summary(self.c.cfg, saved))
        run.start(self.c, saved, self.original, "查看模式")
        with patch.object(review.settings, "save", side_effect=OSError()):
            self.c.cancel()
        self.assertEqual(len(self.c.cfg.skill_results), 2)
        self.assertIsNone(self.s.skill_trial)
        cfg = Settings.load(self.c.prefs_path)
        cfg.skill_results.extend([None, {}, dict(cfg.skill_results[0], done=True), dict(cfg.skill_results[1], done=0)])
        self.assertEqual(len(review.history(cfg, saved)), 2)

    def test_unverified_goal_group_not_treated_as_success(self):
        from tests.actions.test_software import learn, palette
        saved = library.change(self.c, None, learn())
        self.feed.latest.return_value = f = palette()
        run.start(self.c, saved, saved.match(f.snapshot), "示范")
        self.s.worklist.submitted()
        self.s.worklist = None
        self.c.on_message(self.c.generation, "result", "已受理")
        self.assertIn("待核实", review.summary(self.c.cfg, saved))
        self.assertIn("0/1", review.summary(self.c.cfg, saved))

    def test_generic_preview_invalidated_by_brief_takeover(self):
        from tests.actions.test_software import learn, palette
        f = palette()
        skill = learn()
        original = skill.match(f.snapshot)
        at = f.created + .12
        focus = Activity(True, entered=((f.snapshot.hwnd, f.created + .04),))
        self.feed.latest.return_value = replace(f, created=at, snapshot=replace(f.snapshot, activity=focus, created=at))
        with self.assertRaises(DesktopError):
            run.start(self.c, skill, original, "运行本次")
        self.assertIsNone(self.c.pending)
        self.assertIsNone(self.s.worklist)

    def test_only_compare_a_verified_revision_after_an_unsatisfied_run(self):
        saved = library.change(self.c, None, self.skill)
        current = library.change(self.c, saved, saved.adjust(self.base.snapshot, "高度15厘米"))
        older = tuple(library.versions(self.c.cfg, current))
        self.assertEqual(review.compare(self.c.cfg, current, older), (None, None))
        rows = self.c.cfg.skill_results
        rows.append(dict(key=review.signature(current.export()), state="未完成", done=1, missing=2, seconds=5))
        self.assertEqual(review.compare(self.c.cfg, current, older), (1, None))
        rows.append(dict(key=review.signature(saved.export()), state="已核实", done=2, missing=0, seconds=7))
        self.assertEqual(review.compare(self.c.cfg, current, older), (1, saved))
        self.assertEqual(library.search(self.c.cfg), (current,))
        for state in ("已中断", "待核实"):
            rows[0]["state"] = state
            self.assertEqual(review.compare(self.c.cfg, current, older), (None, None))
        self.assertIsNone(self.c.pending)
