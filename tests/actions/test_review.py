"""以独立架构和业务审查中的反例验证调用边界。"""

from dataclasses import replace
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions.evidence import advice_only, model_answer
from nowtime.application.collaboration import Collaboration
from nowtime.application.modes.native_tools import Gate
from nowtime.application.ports.actions import ActionResult
from nowtime.application.ports.registry import resolve
from nowtime.application.task_memory import resource
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError
from tests.actions.test_task_cycle import panel
from tests.support.session_frames import frame
from tests.apps.test_modeling import scene


class Review(TestCase):
    def setUp(self):
        """模拟后台独立窗口和已启用工具的会话。"""
        self.facts = Collaboration()
        self.router = resolve("actions")
        self.f = panel()
        self.session = Mock(routines=(), after=0, closed=Event(), collaboration=self.facts)
        self.session.options.operate = self.session.options.autonomous = True
        self.session.feed.latest.return_value = self.f
        self.gate = Gate(self.session)

    def test_missing_final_or_wrong_target(self):
        """暂定输入、模型修改参数、越序执行均不能通过。"""
        g = self.gate
        g.arm()
        self.assertNotIn("ticket", g.observe())
        with self.assertRaises(DesktopError):
            g.propose(dict(ticket="", type="set_range", id=2, value=50))
        for words in ("把缩放调到20", "依次展开分类、把缩放调到20"):
            g.arm(words)
            with self.assertRaises(DesktopError):
                g.propose(dict(ticket=g.observe()["ticket"], type="set_range", id=2, value=50))
        g.arm("把缩放调到20")
        p = g.propose(dict(ticket=g.observe()["ticket"], type="set_range"))
        self.assertEqual(p.action["value"], 20)

    def test_same_name_replaced(self):
        """重复读窗不能给同名替换控件重新授权。"""
        g = self.gate
        g.arm("把缩放调到20")
        g.observe()
        snap = self.f.snapshot
        nodes = list(snap.controls)
        nodes[1] = replace(nodes[1], runtime_id=(99,))
        self.session.feed.latest.return_value = replace(self.f, snapshot=replace(snap, controls=tuple(nodes)))
        with patch("nowtime.adapters.apps.browser.controls.is_browser", return_value=False), patch(
                "nowtime.adapters.apps.explorer.controls.explorer", return_value=False):
            with self.assertRaises(DesktopError):
                g.observe()
        self.assertIsNone(g.ticket)

    def test_overlapping_container(self):
        """容器和按钮重叠时，像素与编号仍指向同一未决资源。滑块跨手势同理。"""
        snap = self.f.snapshot
        for kind, role in (("click", 50000), ("drag", 50015)):
            nodes = [replace(snap.controls[i], role=r, box=(200, 100, 700, 180))
                     for i, r in enumerate((50030, role))]
            s = replace(snap, controls=tuple(nodes))
            a = dict(type=kind, x=500, y=500)
            if kind == "drag":
                a.update(to_x=600, to_y=500)
            b = dict(type="click", id=2) if kind == "click" else dict(type="set_range", id=2, value=20)
            self.assertEqual(resource(Plan(s, a, "")), resource(Plan(s, b, "")))

    def test_intervening_user(self):
        """坐标失败后用户进入又离开，仍保留用户刚刚做好的设置。"""
        from nowtime.core.observation import Activity

        snap = replace(frame(1).snapshot, image="mock", controls=(), activity=Activity(True))
        item = Plan(snap, dict(type="click", x=50, y=30), "")
        self.assertTrue(self.facts.miss(item, "missing_control"))
        next_frame = replace(frame(2), autonomous=True)
        current = replace(next_frame.snapshot, created=snap.created+0.2,
                          controls=(replace(next_frame.snapshot.controls[0], checked=True),),
                          activity=Activity(True, entered=((snap.hwnd, snap.created+0.1),)))
        new = self.router.resolve_local(replace(next_frame, snapshot=current), "点击自动换行")
        self.assertIn("已让出", self.facts.summary(current)["任务进展"])
        with self.assertRaisesRegex(DesktopError, "让出"):
            self.facts.guard(new)

    def test_group_rounding(self):
        """组合图像到局部坐标舍入一次，待核实键和实际命中须一致。"""
        from nowtime.adapters.windows.workspace import combine
        from tests.support.groups import _pair

        source, a, b = _pair()
        a = replace(a, rect=(0, 0, 2500, 100),
                    controls=(replace(a.controls[0], role=50000, box=(10, 10, 108, 90)),))
        b = replace(b, rect=(0, 0, 3000, 100), controls=())
        combined = combine(source, (a, b), monotonic())
        self.assertEqual(resource(Plan(combined, dict(type="click", x=36, y=250), "")),
                         resource(Plan(combined, dict(type="click", id=1), "")))

    def test_late_and_manual(self):
        """两步异步结果可分别核实，用户核对后不重建未决项，用户修改不覆写历史。"""
        facts = self.facts
        items = [self.router.resolve_local(self.f, text) for text in ("把缩放调到20", "展开分类")]
        facts.begin("依次把缩放调到20、展开分类")
        for plan in items:
            facts.preparing(plan)
            facts.submitted(plan.action_id)
            facts.finished(ActionResult(plan.action_id, "已受理", "未核实"))
        self.assertEqual(len(facts.book.pending), 2)
        facts.local("已核对第2步")
        facts.observe(replace(panel(2, scale=20).snapshot, created=monotonic()+1))
        facts.observe(replace(panel(3).snapshot, created=monotonic()+2))
        self.assertIn("已满足", facts.local("回查第1步"))
        self.assertIn("未核实", facts.local("回查第2步"))
        self.assertFalse(facts.book.pending)

    def test_explanation(self):
        """保留说明、只读问答和真实失败文案，拦截无证据的模型完成陈述。"""
        for words in ("新任务：如何展开分类", "请先别调整缩放", "教我如何把缩放调到20", "先不要改动任何东西，只说步骤"):
            self.assertTrue(advice_only(words))
        for reply in ("已经把缩放调到20了。", "我已经把这个立方体转了45度。", "圆柱体创建成功。"):
            self.assertIn("没有执行", model_answer(reply, self.f, [], "帮我操作"))
        for q, reply in (("预览已经选中了吗？", "已选中。"), ("如何勾选？", "如果已经勾选，无需再次点击。"),
                         ("建圆柱体", "无法创建，软件已经拒绝请求。")):
            self.assertEqual(model_answer(reply, self.f, [], q), reply)

    def test_phrases(self):
        """选中复选框不会被误当作列表选择。专业意图不能退成盲点。"""
        for words, state in (("选中自动换行", True), ("取消选中自动换行", False)):
            plan = self.router.resolve_local(replace(frame(1), autonomous=True), words)
            self.assertEqual(plan.action, dict(type="set_checked", id=1, checked=state))
        f = scene()
        for words in ("建立一个标准圆柱体", "加个圆柱体", "帮我画个圆柱"):
            self.assertEqual(self.router.resolve_local(f, words).action["type"], "app_blender_cylinder")
        for words in ("将面前这个立方体转个向", "将面前这个立方体转个方向", "帮我把这个立方体换个朝向",
                      "把选中立方体转一转", "把选中的圆柱体绕Z轴旋转45度"):
            with self.assertRaises(DesktopError):
                self.router.resolve_local(f, words)
        missing = replace(f, snapshot=replace(f.snapshot, title="Blender", capabilities=()))
        with self.assertRaisesRegex(DesktopError, "未取得"):
            self.router.resolve_local(missing, "建一个标准圆柱体")
