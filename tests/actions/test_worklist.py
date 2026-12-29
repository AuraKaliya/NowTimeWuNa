"""验证让出相关对象与读回效果。只使用合成的两个窗口。"""

from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event

from nowtime.adapters.windows.workspace import combine
from nowtime.application.actions.worklist import checklist
from nowtime.application.actions import worklist, dispatch
from nowtime.application import coordination
from nowtime.application.actions.execution import ActionFence
from nowtime.application.session import Options, Session
from nowtime.application.ports.registry import resolve
from nowtime.adapters.windows import background
from nowtime.core.observation import Activity, DesktopError, Frame
from tests.support.groups import _pair


def scene(values=(False, False), *, held=0, sequence=1, swapped=False):
    """两个窗口使用相同的运行时编号，名称和选中状态相互独立。"""
    src, a, b = _pair()
    clients = []
    for i, window in enumerate((a, b)):
        node = replace(window.controls[0], role=50002, kind="复选框", name=("显示行号", "自动换行")[i],
                       checked=values[i], selected=None, runtime_id=(3,) if swapped and not i else (1,))
        clients.append(replace(window, controls=(node,)))
    snap = combine(src, clients, monotonic())
    activity = Activity(True, ((clients[held-1].hwnd, "前台"),) if held else (), (held,) if held else ())
    snap = replace(snap, activity=activity)
    return Frame(sequence, snap.created, False, None, snap.text, snap, snap.rect, snap.title, True)


class WorklistTests(TestCase):
    def test_only_explicit_authorized_independent_goals(self):
        f = scene()
        for text in ("不要分别勾选显示行号、自动换行", "分别勾选显示行号、自动换行吗？", "勾选显示行号"):
            self.assertIsNone(checklist(f, text))
        self.assertIsNone(checklist(replace(f, autonomous=False), "分别勾选显示行号、自动换行"))
        for text in ("分别勾选显示行号、未知", "分别勾选显示行号、显示行号"):
            with self.assertRaises(DesktopError):
                checklist(f, text)

    def test_independent_and_human_completion(self):
        f = scene(held=1)
        task = checklist(f, "分别勾选显示行号、自动换行")
        self.assertEqual(task.choose(f).action["id"], 2)
        task.submitted()
        self.assertIsNone(task.choose(scene((True, True), held=1, sequence=2)))
        self.assertFalse(task.complete)
        self.assertIsNone(task.choose(scene((True, True), sequence=3)))
        self.assertTrue(task.complete)
        self.assertIn("2/2", task.status())

    def test_dependency_never_runs_after_conflict(self):
        f = scene(held=1)
        task = checklist(f, "依次勾选显示行号、自动换行")
        self.assertIsNone(task.choose(f))
        self.assertIsNone(task.choose(scene(sequence=2)))
        self.assertFalse(task.complete)
        self.assertIn("让出", task.status())

    def test_no_input_during_uncertain_routing_then_recheck(self):
        f = scene()
        task = checklist(f, "分别勾选显示行号、自动换行")
        missed = replace(f, snapshot=replace(f.snapshot, activity=Activity(False)))
        self.assertIsNone(task.choose(missed))
        self.assertEqual(task.choose(scene(sequence=2)).action["id"], 1)

    def test_do_not_reissue_or_rebind_to_replacement(self):
        f = scene()
        task = checklist(f, "依次勾选显示行号、自动换行")
        self.assertEqual(task.choose(f).action["id"], 1)
        task.submitted()
        self.assertIsNone(task.choose(scene(sequence=2)))
        self.assertIsNone(task.choose(scene((True, False), swapped=True, sequence=3)))
        self.assertFalse(task.complete)

    def test_verified_then_changed_is_distinct_from_unconfirmed(self):
        """回执核实后同一项变回原值，须明确让出。未知效果不得推定为接管。"""
        for verified, note, absent in ((False, "效果待核对", "核实后状态改变"),
                                       (True, "核实后状态改变，已让出", "效果待核对")):
            f = scene()
            task = checklist(f, "依次勾选显示行号、自动换行")
            self.assertEqual(task.choose(f).action["id"], 1)
            task.submitted(verified=verified)
            for seq in (2, 3):
                self.assertIsNone(task.choose(scene(sequence=seq)))
                self.assertIn(note, task.status())
                self.assertNotIn(absent, task.status())
                self.assertIn("等待前置结果", task.status())
            self.assertFalse(task.complete)

    def test_model_state_goals_require_revalidation_in_same_window(self):
        f = scene()
        # 两个不同运行时身份仍在同一窗口。外部输入记录跨帧保留。
        window = f.snapshot.clients[0]
        second = replace(window.controls[0], name="自动换行", runtime_id=(2,), box=(31, 10, 50, 30))
        snap = replace(window, controls=(*window.controls, second), activity=Activity(True), coverage="可见范围")
        f = replace(f, snapshot=snap)
        entries = [dict(id=key, requires=deps, feature=dict(type="set_checked", target=label, checked=True))
                   for key, label, deps in (("a", "显示行号", []), ("b", "自动换行", ["a"]))]
        task = worklist.from_model(f, dict(type="goals", items=entries))
        partial = replace(f, snapshot=replace(snap, coverage="部分"))
        with self.assertRaises(DesktopError):
            worklist.from_model(partial, dict(type="goals", items=entries))
        occupied = replace(snap, activity=Activity(True, ((snap.hwnd, "前台"),)))
        self.assertIsNone(task.choose(replace(f, snapshot=occupied)))
        updated = replace(snap, controls=(replace(snap.controls[0], checked=True), second),
                          activity=Activity(True, entered=((snap.hwnd, f.created+.01),)))
        follow = replace(f, snapshot=updated, version=2, created=f.created+.02)
        self.assertEqual(task.choose(follow).action["id"], 2)
        self.assertFalse(task.steps[0].issued)
        with self.assertRaises(DesktopError):
            worklist.from_model(f, dict(type="goals", items=[entries[0], dict(entries[1], feature=entries[0]["feature"])]))
        with self.assertRaises(DesktopError):
            worklist.from_model(f, dict(type="goals", items=[dict(entries[0], feature=dict(type="click", target="显示行号")), entries[1]]))

    def test_dependency_can_advance_on_verified_state(self):
        f = scene((True, False))
        task = checklist(f, "依次勾选显示行号、自动换行")
        self.assertEqual(task.choose(f).action["id"], 2)
        task.submitted()
        self.assertIsNone(task.choose(scene((False, True), sequence=2)))
        self.assertFalse(task.complete)
        self.assertIn("显示行号", task.status())


class WorkflowTests(TestCase):
    """联通本地命令、预告、调度、真实执行契约和会话回读，隔离最后的设备调用。"""

    def setUp(self):
        self.start = scene()
        self.feed = Mock()
        self.feed.latest.return_value = self.start
        session = Session(Options(self.start.snapshot.source, operate=True, autonomous=True),
                          Mock(), lambda *_: self.feed)
        self.addCleanup(session.close)
        self.owner = c = Mock(session=session, deep=None, pending=None, closing=False, generation=1, busy=True,
                              working=False, near=False, modal=None, steps=[], stop=Event(), action_fence=ActionFence())
        c.native.call = None
        c.commands.generation = 1
        c.work.side_effect = lambda f, **_: f(c.stop, lambda k, v: c.on_message(1, k, v))
        c.on_message.side_effect = lambda *args: coordination.on_message(c, *args)
        c.cancel.side_effect = lambda: coordination.cancel(c)
        self.schedule = self.enterContext(patch.object(coordination, "schedule"))
        self.execute = self.enterContext(patch.object(background, "execute",
            side_effect=lambda snap, a, stop: stop.before_write()))
        self.enterContext(patch("nowtime.adapters.apps.explorer.controls.explorer", return_value=False))
        self.enterContext(patch("nowtime.adapters.windows.foreground.is_browser", return_value=False))

    def begin(self):
        task = resolve("actions").resolve_local(self.start, "分别勾选显示行号、自动换行")
        self.owner.on_message(1, "proposal", task)
        self.assertEqual(self.owner.pending.action["id"], 1)
        self.assertEqual(self.schedule.call_count, 1)
        return task

    def sample(self, *args, **kw):
        f = scene(*args, **kw)
        # 合成严格晚于动作退出的采样，不依赖 Windows 时钟的刻度。
        at = max(f.created, self.owner.session.after + 0.001)
        f = replace(f, created=at, snapshot=replace(f.snapshot, created=at))
        self.feed.latest.return_value = f
        worklist.advance(self.owner, f, monotonic())

    def test_user_switches_during_preview(self):
        task = self.begin()
        self.feed.latest.return_value = scene(held=1, sequence=2)
        dispatch.execute(self.owner, True)
        self.execute.assert_not_called()
        self.sample(held=1, sequence=3)
        self.assertEqual(self.owner.pending.action["id"], 2)
        dispatch.execute(self.owner, True)
        self.execute.assert_called_once()
        self.assertEqual(self.execute.call_args.args[0].hwnd, 22)
        self.sample((True, True), sequence=4)
        self.assertTrue(task.complete)
        self.assertIsNone(self.owner.session.worklist)
        self.assertEqual(len(self.owner.steps), 0)
        self.assertIn("已核实 2/2", self.owner.panel.add.call_args.args[0])

    def test_stop_removes_every_queued_write(self):
        self.begin()
        self.owner.commands.generation = 1
        coordination.cancel(self.owner)
        self.sample(sequence=2)
        dispatch.execute(self.owner, True)
        self.execute.assert_not_called()
        self.assertIsNone(self.owner.session.worklist)

    def test_dependency_changed_while_awaiting_second_step(self):
        self.start = scene((True, False))
        self.feed.latest.return_value = self.start
        task = checklist(self.start, "依次勾选显示行号、自动换行")
        self.owner.on_message(1, "proposal", task)
        self.assertEqual(self.owner.pending.action["id"], 2)
        self.feed.latest.return_value = scene((False, False), sequence=2)
        dispatch.execute(self.owner, True)
        self.execute.assert_not_called()

    def test_single_action_occupied_at_commit(self):
        """资源线程准备写入时已切回目标，须让出且不能点击。"""
        item = self.begin().plan
        self.owner.session.worklist = None
        commits = []

        def late(snap, action, stop):
            """模拟预告复核完成之后、实际提交之前接管。"""
            self.feed.latest.return_value = scene(held=1, sequence=2)
            stop.before_write()
            commits.append(action)

        self.execute.side_effect = late
        dispatch.execute(self.owner, True)
        self.assertEqual(commits, [])
        self.assertEqual(self.owner.action_fence.last.submission, "未发出")
        self.assertTrue(self.owner.session.collaboration.yielded(item))

    def test_dependency_changed_inside_worker(self):
        self.start = scene((True, False))
        self.feed.latest.return_value = self.start
        task = checklist(self.start, "依次勾选显示行号、自动换行")
        self.owner.on_message(1, "proposal", task)
        commits = []

        def change_first(snap, action, stop):
            self.feed.latest.return_value = scene((False, False), sequence=2)
            stop.before_write()
            commits.append(action)

        self.execute.side_effect = change_first
        dispatch.execute(self.owner, True)
        self.assertFalse(commits)
        self.assertEqual(self.owner.action_fence.last.submission, "未发出")

    def test_completion_after_takeover_resumes_only_unfinished_dependent(self):
        initial = scene(held=1)
        self.feed.latest.return_value = initial
        task = checklist(initial, "依次勾选显示行号、自动换行")
        self.owner.on_message(1, "proposal", task)
        task.after -= 5
        self.sample(held=1, sequence=2)
        self.assertIs(self.owner.session.worklist, task)
        self.assertIsNone(task.plan)
        self.sample((True, False), sequence=3)
        self.assertEqual(self.owner.pending.action["id"], 2)
        self.assertFalse(task.steps[0].issued)

    def test_late_user_completion_only_updates_observation(self):
        initial = scene(held=1)
        self.feed.latest.return_value = initial
        self.feed.history.return_value = ()
        task = checklist(initial, "分别勾选显示行号、自动换行")
        task.steps[1].retired = True
        c = self.owner
        c.on_message(1, "proposal", task)
        task.after -= 5
        self.sample(held=1, sequence=2)
        self.assertIs(c.session.review, task)
        self.feed.latest.return_value = scene((True, False), sequence=3)
        c.session.sample(monotonic())
        self.assertIn("1/2", c.session.collaboration.status())
        self.feed.latest.return_value = scene((True, True), sequence=4)
        c.session.sample(monotonic())
        self.assertIn("2/2", c.session.collaboration.status())
        self.assertIsNone(c.session.review)
        self.schedule.assert_not_called()
        self.execute.assert_not_called()

    def test_model_takes_fresh_look_and_cannot_return_to_previously_held_window(self):
        session = self.owner.session
        task = checklist(self.start, "分别勾选显示行号、自动换行")
        plan = task.choose(self.start)
        self.owner.pending = plan
        self.feed.latest.return_value = scene(held=1, sequence=2)
        dispatch.execute(self.owner, True)
        self.execute.assert_not_called()
        self.owner.analyze.assert_called_once()
        self.assertTrue(session.collaboration.yielded(plan))
        latest = scene(sequence=3)
        summary = session.collaboration.summary(latest.snapshot)
        self.assertEqual(summary["本轮已让出控件"], [1])
        with self.assertRaisesRegex(DesktopError, "让出"):
            session.collaboration.guard(replace(plan, snapshot=latest.snapshot))
        other = replace(plan, snapshot=latest.snapshot, action={"type": "click", "id": 2})
        session.collaboration.guard(other)
        session.begin("重选第一项")
        session.collaboration.guard(plan)
