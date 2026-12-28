"""合成长任务，对照短期对话裁剪、回查、打断和会话过期。"""

import json
from dataclasses import asdict, replace
from time import monotonic, time_ns
from unittest import TestCase
from unittest.mock import Mock

from nowtime.application import coordination
from nowtime.application.collaboration import Collaboration
from nowtime.application.ports.actions import ActionResult
from nowtime.application.session import Session, Options
from nowtime.application.task_memory import Checkpoint
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError
from tests.support.session_frames import SRC, frame


class TaskMemoryTests(TestCase):
    def setUp(self):
        """只绑定合成目标。"""
        self.facts = Collaboration()
        original = frame(1).snapshot
        self.snap = replace(original, controls=(replace(original.controls[0], role=50000, checked=None),))
        self.plan = Plan(self.snap, {"type": "click", "id": 1}, "不保存窗口标题")

    def step(self, verified=True):
        """驱动同一资源的实际提交与结束边界。"""
        plan = replace(self.plan, action_id=f"test-{self.facts.book.sequence}")
        self.facts.preparing(plan)
        self.facts.submitted(plan.action_id)
        self.facts.finished(ActionResult(plan.action_id, "已受理" if verified else "可能已发出",
                                         "已满足" if verified else "未核实"))

    def fresh(self):
        """只授权当前合成窗口，不初始化设备和模型。"""
        feed = Mock()
        feed.history.return_value = ()
        s = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: feed)
        self.addCleanup(s.close)
        # 模拟首帧确实晚于授权，不能依赖 Windows 在相邻调用之间推进系统时钟。
        s.started -= 1
        feed.latest.return_value = frame(1)
        s.sample(monotonic())
        return s

    def test_manual_checkpoint_excludes_authority(self):
        """保留审阅后的任务事实，待核对的结果不能变成已确认的动作。"""
        self.facts.begin("整理项目，保留原件")
        self.step()
        self.step(False)
        goal, limits, latest, prior, count, pending = self.facts.summary_for_save()
        self.assertEqual((count, pending, latest, prior), (1, (2,), "", ""))
        item = Checkpoint(time_ns()-1_000_000, goal, limits, "先核实附件去向", count, pending)
        exported = json.dumps(asdict(item))
        for field in ("fixture", "hwnd", "pid", "action_id", "ticket", "test-1", "commands"):
            self.assertNotIn(field, exported)
        self.assertEqual(Checkpoint.parse(json.loads(exported)), item)
        s = self.fresh()
        view = s.review_scene()
        with self.assertRaises(DesktopError):
            s.resume(item, view, confirmed=False)
        s.resume(item, view, confirmed=True)
        self.assertEqual(s.collaboration.book.goal, goal)
        self.assertEqual(s.collaboration.book.constraints, list(limits))
        self.assertEqual(s.collaboration.book.outcomes(), {})
        self.assertEqual(s.collaboration.book.steps, {})
        self.assertFalse(s.last_user or s.dialogue or s.navigation.enabled)
        self.assertIn("核实附件", s.collaboration.local("查看任务进度"))
        self.assertIn("历史线索", s.collaboration.encode(view.snapshot))
        s.notify.assert_not_called()
        with self.assertRaises(DesktopError):
            s.resume(item, view, confirmed=True)

    def test_checkpoint_needs_new_grant_and_stable_scene(self):
        """原授权、临时缺帧、同名异物、断流和审阅期间修改都不能直接载入。"""
        old = self.fresh()
        item = Checkpoint(time_ns()-1_000_000, "更新选中项目", (), "", 0, (2,))
        old.authorized_at = item.created - 1
        with self.assertRaises(DesktopError):
            old.resume(item, old.review_scene(), confirmed=True)
        s = self.fresh()
        first = s.review_scene()
        for later in (None, replace(first, snapshot=replace(first.snapshot, pid=99)),
                      replace(first, continuity=1), replace(first, text="用户已经修改了目标"),
                      replace(first, snapshot=replace(first.snapshot, controls=()))):
            with self.subTest(later=type(later)):
                s.feed.latest.return_value = later
                with self.assertRaises(DesktopError):
                    s.resume(item, first, confirmed=True)
                self.assertFalse(s.collaboration.revision)
        s.feed.latest.return_value = first
        s.close()
        with self.assertRaises(DesktopError):
            s.resume(item, first, confirmed=True)

    def test_checkpoint_rejects_private_or_replayable_data(self):
        """禁止将配置、路径、凭据或未退出的步骤夹进任务摘要。"""
        item = Checkpoint(time_ns(), "整理报告", (), "", 0, ())
        row = json.loads(json.dumps(asdict(item)))
        for fields in (dict(command="run"), dict(goal="密码不可见"), dict(notes="https://test.invalid"),
                       dict(notes=r"D:\资料\工作"), dict(pending=[True]), dict(verified=-1), dict(constraints=["a"*241])):
            with self.assertRaises(ValueError):
                Checkpoint.parse({**row, **fields})
        self.facts.preparing(self.plan)
        with self.assertRaises(DesktopError):
            self.facts.summary_for_save()

    def test_compression(self):
        """超过短期历史与详细记录容量后保留早期约束、改口和未核实项。"""
        facts = self.facts
        facts.begin("建圆柱体，半径10毫米，不要移动原件")
        self.step(False)
        for i in range(150):
            facts.begin("现在进度如何？")
            self.step()
        facts.begin("半径改成20毫米")
        view = facts.summary(self.snap)["任务记录"]
        self.assertEqual(len(facts.book.steps), 128)
        self.assertEqual(len(view["近期步骤"]), 4)
        self.assertIn("不要移动原件", view["历次条件按时间排列"])
        self.assertIn("半径改成20毫米", view["历次条件按时间排列"])
        self.assertLess(len(json.dumps(view, ensure_ascii=False)), 800)
        self.assertIn("未核实", facts.local("回查第1步"))
        self.assertNotIn("不保存窗口标题", str(view))
        self.assertIn("已满足", facts.local("回查第150步"))
        facts.begin("新任务：检查列表")
        self.assertNotIn("毫米", facts.encode(self.snap))
        with self.assertRaises(DesktopError):
            facts.guard(self.plan)
        facts.local("已核对第1步")
        facts.guard(self.plan)
        facts.close()
        self.assertIsNone(facts.local("任务进度"))

    def test_interrupted(self):
        """用户核对不能跳过执行退出，清除摘要也不会清掉未决写入。"""
        facts = self.facts
        facts.begin("输入密码 private")
        facts.preparing(self.plan)
        facts.submitted(self.plan.action_id)
        self.assertNotIn("private", facts.encode(self.snap))
        facts.local("清除任务记录")
        facts.local("已核对第1步")
        with self.assertRaises(DesktopError):
            facts.guard(self.plan)
        facts.finished(ActionResult(self.plan.action_id, "可能已发出", "未核实"))
        facts.begin("交还操作")
        with self.assertRaises(DesktopError):
            facts.guard(self.plan)
        facts.local("已核对第1步")
        facts.guard(self.plan)
        self.assertIn("未核实", facts.local("回查第1步"))

    def test_local_query(self):
        """真实协调入口不将任务查询发给模型或执行器。"""
        session = Session(Options(SRC, autonomous=True, operate=True), Mock(), lambda *_: Mock())
        self.addCleanup(session.close)
        session.begin("不要关闭原件")
        for _ in range(14):
            session.remember("assistant", "已观察")
        self.assertNotIn("原件", str(session.dialogue))
        self.assertIn("原件", session.collaboration.encode(self.snap))
        owner = Mock(session=session, busy=False, working=False, pending=None, deep=None)
        owner.native.call = None
        coordination.direct(owner, "任务进度")
        owner.start.assert_not_called()
        self.assertEqual(owner.panel.add.call_count, 2)

    def test_readonly_menu_keeps_execution_and_disallows_stale_scope(self):
        """点击菜单不影响已授权动作，旧菜单不得更改新共享或恢复授权。"""
        session = Session(Options(SRC, autonomous=True, operate=True), Mock(), lambda *_: Mock())
        self.addCleanup(session.close)
        owner = Mock(session=session, working=True, closing=False)
        coordination.quick(owner, self.facts, "查看任务进度")
        coordination.quick(owner, session.collaboration, "交还操作")
        owner.panel.add.assert_not_called()
        coordination.quick(owner, session.collaboration, "查看任务进度")
        owner.panel.add.assert_called_once()
        owner.hold.assert_not_called()
        owner.start.assert_not_called()

    def test_fail_closed_on_overflow(self):
        """保护条件超限时须重新声明目标。"""
        self.facts.begin("绝对不要" + "甲" * 900)
        with self.assertRaises(DesktopError):
            self.facts.guard(self.plan)
        self.facts.begin("新任务：只核对")
        self.facts.guard(self.plan)
