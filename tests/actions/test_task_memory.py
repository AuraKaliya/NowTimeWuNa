"""合成长任务，对照短期对话裁剪、回查、打断和会话过期。"""

import json
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from nowtime.application import coordination
from nowtime.application.collaboration import Collaboration
from nowtime.application.ports.actions import ActionResult
from nowtime.application.session import Session, Options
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
