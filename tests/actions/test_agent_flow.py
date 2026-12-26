"""未见普通窗口任务经过正式授权、控件观察、后台提交和终态核对。"""

from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps import exploration
from nowtime.application.actions import control_intent, daily, online
from nowtime.application.actions.execution import ActionFence
from nowtime.application.actions.visual_budget import ObservationBudget
from nowtime.application.session import Options, Session
from nowtime.core.observation import Activity, DesktopError, Frame, Source
from tests.desktop import test_explore as windows


class ControlFlow(TestCase):
    """只替换外部系统接口和传输，不预设实际菜单。"""

    def setUp(self):
        """控件文字故意使用未登记的对象名。"""
        windows.ExploreTests.setUp(self)
        self.enterContext(patch.object(exploration.session, "find", return_value=None))
        self.enterContext(patch.object(exploration.win32gui, "GetClassName", return_value="snow"))
        self.words = "让「夜光轮廓」处于勾选状态"
        self.goal = dict(navigate=False, writes=[dict(kind="toggle", name="夜光轮廓", value=True)])
        self.snap = replace(windows.frame(windows.node("夜光轮廓", 78, 50002, checked=False)), activity=Activity(True))
        self.frame = Frame(1, self.snap.created, True, None, "", self.snap, self.snap.rect, autonomous=True)
        feed = Mock()
        feed.latest.return_value = self.frame
        opts = Options(Source(114, self.snap.title, 331, False), operate=True, autonomous=True, progressive=True)
        self.session = Session(opts, Mock(), factory=lambda *_: feed)
        self.session.begin(self.words)
        self.send = self.enterContext(patch.object(online.turns.providers, "stream"))
        self.post = Mock()

    def plan(self, *replies):
        """操作执行器仅在实际请求提交时更新模拟软件。"""
        self.send.side_effect = [[json.dumps(r)] for r in replies]
        return daily.run(self.session, object(), self.frame, self.words, self.stop, self.post, ActionFence())

    def test_checked(self):
        """两次核权都只有原话，写入走真实端口，核验读取新状态。"""
        def write(snap, action, grant):
            grant.before_write()
            self.assertEqual(action, dict(type="set_checked", id=1, checked=True))
            self.snap = replace(snap, controls=(replace(snap.controls[0], checked=True),))

        self.submit.side_effect = write
        self.assertTrue(self.plan(self.goal, self.goal, {"choose":1}, {"finish":[]}, {"verdict":"satisfied"}))
        self.post.assert_called_with("result", "已核实目标状态。")
        self.submit.assert_called_once()
        intake, scope = [a.args[1] for a in self.send.call_args_list[:2]]
        self.assertNotEqual(intake[0], scope[0])
        for request in (intake, scope):
            self.assertEqual(json.loads(request[1]["content"]), {"用户原话":self.words})

    def test_divergence(self):
        """第二次不同意写入或模型混入额外参数时不创建动作。"""
        with self.assertRaises(DesktopError):
            self.plan(self.goal, dict(navigate=False, writes=[]))
        self.submit.assert_not_called()
        self.sample.assert_not_called()

    def test_no_effect(self):
        """设备受理但未改变实际开关时停止，不重放，不接受后续满意声明。"""
        self.submit.side_effect = lambda snap, action, grant: grant.before_write()
        with self.assertRaises(DesktopError):
            self.plan(self.goal, self.goal, {"choose":1}, {"finish":[]}, {"verdict":"satisfied"})
        self.submit.assert_called_once()
        self.assertTrue(self.session.collaboration.book.pending)

    def test_cross_page(self):
        """只读翻页保持先前展示的同帧文本，翻页前未展示的值不能作答。"""
        words = "告诉我交付码和错误编号"
        self.session.begin(words)
        self.words = words
        self.snap = replace(self.snap, controls=(
            windows.node("错误编号：AZ-62", 501, 50020),
            *(windows.node(f"错误编号说明{i}", i, 50020) for i in range(180)),
            windows.node("交付码：SD-93", 502, 50020)))
        self.plan(dict(navigate=False,writes=[]), {"choose":1},
                  {"finish":["SD-93","AZ-62"]}, {"verdict":"satisfied"})
        self.post.assert_called_with("result", "已核实目标状态。SD-93、AZ-62")
        self.submit.assert_not_called()
        self.assertEqual(self.session.collaboration.book.sequence, 0)
        for call in self.send.call_args_list[-2:]:
            data = json.loads(call.args[1][1]["content"])
            self.assertIn("错误编号：AZ-62", data["已查看其它页"]["文本摘要"])
            self.assertEqual(data["已生效历史"], [])

    def test_conflicting_authorization(self):
        """即使两次给出一致提案，输入内容和反向状态仍不能授权操作。"""
        for words in ("取消勾选「夜光轮廓」", "让「夜光轮廓」处于未勾选状态", "在备注中输入「夜光轮廓」",
                      "把夜光轮廓勾选，保留「雾光」不变"):
            with self.subTest(words=words), self.assertRaises(ValueError):
                control_intent.parse(self.goal, words)

    def test_negative_state_separated_by_target(self):
        """取消已有状态与否定执行分开核实，正反两种错误方向都必须拦截。"""
        name = "夜光轮廓"
        inverse = dict(navigate=False, writes=[dict(kind="toggle", name=name, value=False)])
        for words in ("移除夜光轮廓的勾选", "取消「夜光轮廓」这一项的勾选状态", "去掉“夜光轮廓”的勾"):
            with self.subTest(words=words):
                self.assertFalse(control_intent.parse(inverse, words).writes[0][-1])
                with self.assertRaises(ValueError):
                    control_intent.parse(self.goal, words)
        for words in ("禁止取消夜光轮廓的勾选", "重新勾选夜光轮廓", "取消「夜光轮廓」再勾选"):
            with self.subTest(words=words), self.assertRaises(ValueError):
                control_intent.parse(inverse, words)

    def test_literal(self):
        """禁止输入内容派生出授权，不接受伪布尔、截断名称和否定命令。"""
        text = "往雾色注记里放入「勾选荧光」"
        raw = dict(navigate=False, writes=[dict(kind="edit", name="雾色注记", value="勾选荧光")])
        scope = control_intent.parse(raw, text)
        self.assertEqual(scope.writes, (("edit", "雾色注记", "勾选荧光"),))
        self.assertNotIn("荧光", scope.labels)
        for value, words in (
                (dict(raw, writes=raw["writes"] + [dict(kind="toggle", name="荧光", value=True)]), text),
                (raw, text.replace("「","").replace("」","")), (dict(self.goal, navigate=1), self.words),
                (self.goal, "不要" + self.words), (self.goal, self.words.replace("轮廓","轮廓二")),
                (dict(self.goal, writes=[dict(kind="toggle", name="夜光轮廓", value=1)]), self.words)):
            with self.subTest(words=words), self.assertRaises(ValueError):
                control_intent.parse(value, words)


class Budget(TestCase):
    def test_increment_and_reserve(self):
        """独立翻页能续期，重复视野、硬上限以及核验预留均不能绕过。"""
        guard = Mock()
        guard.is_set.return_value = False
        with patch("nowtime.application.actions.visual_budget.monotonic", return_value=0) as clock:
            budget = ObservationBudget(guard)
            budget.intake = 2
            with self.assertRaises(DesktopError):
                budget.check(8)
            budget.progress("new")
            budget.check(8)
            with self.assertRaises(DesktopError):
                budget.progress("new")
            for i in range(40):
                budget.progress(i, navigation=True)
            self.assertEqual((budget.allowance, guard.deadline), (36, 180))
            with self.assertRaises(DesktopError):
                budget.check(34)
            clock.return_value = 176
            budget.check(30)
            with self.assertRaises(DesktopError):
                budget.check(30, reserve=True)
