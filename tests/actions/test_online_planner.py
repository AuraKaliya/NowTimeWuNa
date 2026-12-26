"""验证模型决策不可被本地成功掩盖，采用合成帧与内存回复，不触碰桌面或真实网络。"""

from dataclasses import replace
import json
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions import online
from nowtime.application.session import Options, Session
from nowtime.core.observation import DesktopError
from nowtime.core.profiles import ProviderError, TransientProviderError
from tests.actions.test_task_cycle import panel
from tests.support.session_frames import SRC


class PlannerTests(TestCase):
    """只向受限模型入口交付白名单结构，拒绝未获准的值与目标。"""

    def setUp(self):
        self.f = panel()
        self.guard = Mock()
        self.guard.allow.side_effect = lambda node: node.name in ("分类", "缩放", "预览")
        self.p = online.OnlinePlanner(self.guard)
        self.s = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: Mock(), planner=self.p)
        self.addCleanup(self.s.close)
        self.ask = self.enterContext(patch.object(online.turns.providers, "stream"))
        self.post = Mock()
        self.steps = [dict(type="expand", id=1), dict(type="set_range", id=2, value=20),
                      dict(type="select", id=3)]
        self.words = "依次展开分类、把缩放调到20、选中预览"
        self.stop = Event()

    def plan(self, *answers):
        self.ask.side_effect = [[json.dumps(a)] for a in answers]
        self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)

    def test_first_decision(self):
        """必须先得到模型的完整清单，实际提议与用户原话对应。"""
        self.plan({"mode": "act", "steps": self.steps})
        self.guard.check.assert_called_once_with(self.f)
        event, work = self.post.call_args.args
        self.assertEqual(event, "proposal")
        self.assertEqual(len(work.steps), 3)
        self.assertTrue(self.p.decisions[0]["已绑定"])

    def test_wrong_goals_are_not_replaced_locally(self):
        """即使原话可由本机独立完成，缺动作、目标或依赖有误都不发出。"""
        for steps in (self.steps[:-1], self.steps[::-1], self.steps[:1]+[dict(self.steps[1], value=30)]+self.steps[2:],
                      [dict(self.steps[0], id=True), *self.steps[1:]]):
            with self.subTest(steps=steps), self.assertRaises(DesktopError):
                self.plan(*[dict(mode="act", steps=steps)]*2)
        self.post.assert_not_called()

    def test_cancel_and_duplicate_fields(self):
        self.ask.return_value = ['{"mode":"refuse","mode":"act","steps":[]}']
        with self.assertRaises(DesktopError):
            self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        self.assertFalse(self.p.decisions)
        self.stop.set()
        with self.assertRaises(DesktopError):
            self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        self.assertEqual(self.ask.call_count, 2)
        self.post.assert_not_called()

    def test_data_boundary(self):
        """屏幕、原始标题、任意文本与被过滤的控件都不出站。"""
        snap = replace(self.f.snapshot, image="PRIVATE_IMAGE", title="PRIVATE_TITLE",
                       controls=tuple(replace(n, kind="PRIVATE_ROLE") for n in self.f.snapshot.controls))
        self.f = replace(self.f, snapshot=snap, text="PRIVATE_FRAME", image="PRIVATE_IMAGE")
        self.plan({"mode": "act", "steps": self.steps})
        body = self.ask.call_args.args[1][1]["content"]
        self.assertNotIn("PRIVATE", body)
        self.assertNotIn("备注", body)
        self.assertNotIn("verify", body)

    def test_reversal_is_not_hidden_in_review(self):
        """已核实后改变的证据要可见，不能外传窗口文字或直接给出模型应答。"""
        feedback = online.status("已核实 0/2 项。「私人标题」核实后状态改变，已让出，「目标」等待前置结果")
        self.assertIn("核实后状态改变", feedback)
        self.assertIn("等待前置结果", feedback)
        self.assertNotIn("私人标题", feedback)
        self.assertNotIn("yielded", feedback)

    def test_review_keeps_temporal_order_without_goal_text(self):
        """先完成、再变回原值，与从未提交的后续目标在模型输入中必须可区分。"""
        self.plan({"mode": "act", "steps": self.steps})
        work = self.post.call_args.args[1]
        work.choose(self.f)
        work.submitted(verified=True)
        work.choose(replace(self.f, version=self.f.version + 1))
        self.ask.side_effect = [['{"verdict":"unknown"}']]
        self.p.review(Mock(), self.f, self.words, [], work.status(), self.stop)
        raw = json.loads(self.ask.call_args.args[1][1]["content"])
        rows = raw["清单回读"]
        self.assertEqual(rows[0], {"步骤": 1, "已提交": True, "曾核实满足": True, "末次核实满足": False,
                                   "前置步骤": [], "状态改变": True})
        self.assertFalse(rows[1]["已提交"])
        self.assertEqual(rows[1]["前置步骤"], [1])
        self.assertNotIn("分类", str(rows))
        self.assertEqual(self.p.verdict, "unknown")

    def test_relocation_distinguishes_unissued_from_takeover(self):
        """重定位前的提议无写入，须让复核模型看到后一次提交前后的不同现场。"""
        from nowtime.application.ports.actions import ActionResult
        self.p.decisions = [{"意图": "act", "动作": ["point"], "已绑定": True},
                            {"意图": "act", "动作": ["click"], "已绑定": True}]
        self.p.initial = {"控件": []}
        self.p.bound_scene = {"控件": [{"id": 1, "checked": False}]}
        self.ask.return_value = ['{"verdict":"unknown"}']
        receipts = [ActionResult("a", "未发出", "未核实", recovery="内部原因"),
                    ActionResult("b", "已受理", "已满足")]
        self.p.review(Mock(), self.f, self.words, receipts, "已核实目标状态", self.stop)
        msg = json.loads(self.ask.call_args.args[1][1]["content"])
        self.assertEqual(msg["重新定位"]["请求重采的未发出序号"], [1])
        self.assertEqual(msg["重新定位"]["实际提交序号"], [2])
        self.assertEqual(msg["重新定位"]["最后绑定时观察"], self.p.bound_scene)
        self.assertNotIn("内部原因", str(msg))
        self.assertEqual(self.p.verdict, "unknown")
        receipts[0] = ActionResult("a", "可能已发出", "未核实", recovery="不明")
        self.p.review(Mock(), self.f, self.words, receipts, "待确认", self.stop)
        self.assertNotIn("重新定位", json.loads(self.ask.call_args.args[1][1]["content"]))
        self.post.assert_not_called()

    def test_review_cannot_act(self):
        self.plan({"mode": "act", "steps": self.steps})
        self.ask.side_effect = [['{"verdict":"satisfied","steps":[{"type":"click"}]}']]
        with self.assertRaises(DesktopError):
            self.p.review(Mock(), self.f, self.words, [], "敏感原始信息", self.stop)
        self.assertIsNone(self.p.verdict)
        self.assertNotIn("敏感原始信息", self.ask.call_args.args[1][1]["content"])
        self.post.assert_called_once()

    def test_overlapping_label_cannot_replace_checkbox_id(self):
        """模型选中同名的静态文本时不可偷偷替换成真正的复选框。"""
        base = self.f.snapshot.controls[0]
        item = replace(base, role=50002, name="显示行号", checked=False, expanded=None)
        snap = replace(self.f.snapshot, controls=(item, replace(item, role=50020, runtime_id=(7,))))
        identity = online.worklist.Checkbox.locate(snap, item.name)[0]
        goal = online.worklist.Checkbox(item.name, identity, True, snap.created)
        self.assertFalse(online.matches(snap, dict(type="set_checked", id=2, checked=True), goal))
        self.assertTrue(online.matches(snap, dict(type="set_checked", id=1, checked=True), goal))

    def test_review_keeps_real_receipt_on_failure(self):
        """模型复核失败不能把已提交动作抹成空白，也不能重发。"""
        from tests.desktop.flows.task_turn import Turn
        with patch("nowtime.application.session.open_feed", return_value=Mock()):
            t = Turn("WIN-01", None, SRC)
            self.addCleanup(t.session.close)
            t.session.planner = Mock(decisions=[{"意图": "act"}])
            t.session.planner.review.side_effect = ValueError("格式无效")
            t.fresh = Mock(return_value=self.f)
            t.began = t.answered = online.monotonic()
            t.attempts = [(Mock(), Mock(submission="已受理", effect="已满足"))]
            t.verify_online(self.words)
            self.assertEqual(t.review_error, "ValueError")
            self.assertEqual(len(t.submitted), 1)
            t.c.execute.assert_not_called()

    def test_retry_only_empty_transient_review(self):
        """复核连接未收到内容即中断，仅重试只读调用，重新检查样本身份。"""
        self.plan({"mode": "act", "steps": self.steps})
        self.ask.side_effect = [TransientProviderError("服务中断"), ['{"verdict":"satisfied"}']]
        self.p.review(Mock(), self.f, self.words, [], "已核实 3/3 项", self.stop)
        self.assertEqual(self.p.verdict, "satisfied")
        self.assertEqual([r["用途"] for r in self.p.calls], ["规划", "核验", "核验"])
        self.assertEqual(self.p.calls[1]["异常"], "TransientProviderError")
        self.assertEqual(self.guard.check.call_count, 3)
        self.assertEqual(self.guard.check_words.call_count, 3)
        self.post.assert_called_once()

    def test_partial_error_and_cancellation_never_retry(self):
        """部分回复、鉴权失败及等待期间停止不得重试。"""
        def partial():
            yield '{"mode":'
            raise TransientProviderError("回复流中断")
        self.ask.side_effect = [partial(), ProviderError("凭据缺失"), TransientProviderError("服务中断")]
        for expected in (TransientProviderError, ProviderError):
            with self.assertRaises(expected):
                self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        with patch.object(self.stop, "wait", return_value=True), self.assertRaises(DesktopError):
            self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        self.assertEqual(self.ask.call_count, 3)
        self.post.assert_not_called()

    def test_retry_limit_and_revalidation(self):
        """第二次仍不可用则终止。重试时窗口失效不得出站。"""
        self.ask.side_effect = TransientProviderError("不可用")
        with self.assertRaises(TransientProviderError):
            self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        self.guard.check.side_effect = [None, DesktopError("来源已改变")]
        with self.assertRaisesRegex(DesktopError, "来源已改变"):
            self.p.plan(self.s, Mock(), self.f, self.words, self.stop, self.post)
        self.assertEqual(self.ask.call_count, 3)
        self.post.assert_not_called()

    def test_pause_never_starts_a_new_request(self):
        from tests.desktop.flows.task_turn import Turn
        with patch("nowtime.application.session.open_feed", return_value=Mock()):
            t = Turn("WIN-01", None, SRC)
            self.addCleanup(t.session.close)
            t.session.planner = Mock(decisions=[{"意图": "act"}])
            t.message("已暂停，可以继续说。", "hint")
            t.verify_online(self.words)
            t.session.planner.review.assert_not_called()

    def test_advice_cannot_act(self):
        self.words = "只讲解如何展开分类"
        with self.assertRaisesRegex(DesktopError, "未执行"):
            self.plan({"mode": "act", "steps": self.steps[:1]})
        self.post.assert_not_called()
