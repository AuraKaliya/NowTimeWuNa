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

    def test_do_not_reissue_or_rebind_to_replacement(self):
        f = scene()
        task = checklist(f, "依次勾选显示行号、自动换行")
        self.assertEqual(task.choose(f).action["id"], 1)
        task.submitted()
        self.assertIsNone(task.choose(scene(sequence=2)))
        self.assertIsNone(task.choose(scene((True, False), swapped=True, sequence=3)))
        self.assertFalse(task.complete)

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
        c.cfg.read_aloud = False
        c.work.side_effect = lambda f, **_: f(c.stop, lambda k, v: c.on_message(1, k, v))
        c.on_message.side_effect = lambda *args: coordination.on_message(c, *args)
        c.cancel.side_effect = lambda: coordination.cancel(c)
        self.schedule = self.enterContext(patch.object(coordination, "schedule"))
        self.execute = self.enterContext(patch.object(background, "execute",
            side_effect=lambda snap, a, stop: stop.before_write()))
        self.enterContext(patch("nowtime.adapters.apps.explorer.controls.explorer", return_value=False))
        self.enterContext(patch("nowtime.adapters.apps.browser.controls.is_browser", return_value=False))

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
