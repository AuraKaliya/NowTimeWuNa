"""从用户意图贯通新帧、授权、回执与重新规划。全部使用合成控件。"""

from dataclasses import replace
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.models import tool_calls
from nowtime.adapters.windows import foreground
from nowtime.adapters.windows.workspace import combine
from nowtime.application import coordination
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.collaboration import Collaboration
from nowtime.application.conversation import turns
from nowtime.application.modes.native_tools import Gate
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, DesktopError, Reobserve
from tests.apps.test_modeling import scene
from tests.support.groups import _pair
from tests.support.session_frames import frame


def panel(version=1, expanded=False, scale=10, selected=False, occupied=False):
    """三个状态控件与一个编辑框。同一身份可跨帧重排。"""
    f = frame(version)
    base = replace(f.snapshot.controls[0], checked=None)
    controls = (replace(base, role=50024, name="分类", expanded=expanded),
                replace(base, role=50015, name="缩放", range_value=scale, runtime_id=(6,)),
                replace(base, role=50019, name="预览", selected=selected, runtime_id=(7,)),
                replace(base, role=50004, name="备注", runtime_id=(8,)))
    activity = Activity(True, ((f.snapshot.hwnd, "键盘"),) if occupied else ())
    snap = replace(f.snapshot, controls=controls, activity=activity)
    return replace(f, autonomous=True, snapshot=snap, text=snap.text)


class TaskCycle(TestCase):
    def setUp(self):
        """真实调度目录和单个共享的记录。"""
        self.router = resolve("actions")
        self.f = panel()
        self.facts = Collaboration()

    def test_mixed(self):
        """顺序任务重排后重定位，以每次观察确定真正完成项。"""
        task = self.router.resolve_local(self.f, "依次展开分类、把缩放调到20、选中预览")
        self.assertEqual(task.choose(self.f).action, dict(type="expand", id=1))
        task.submitted()
        second = panel(2, True)
        second = replace(second, snapshot=replace(second.snapshot, controls=second.snapshot.controls[::-1]))
        self.assertEqual(task.choose(second).action, dict(type="set_range", value=20, id=3))
        task.submitted()
        self.assertIsNone(task.choose(panel(3, True, 20, True)))
        self.assertTrue(task.complete)

    def test_no_half_plan(self):
        """遇到占用、相互矛盾、前置状态损失或不可读目标，不执行依赖动作。"""
        for sentence in ("依次展开分类、点击预览", "分别展开分类、折叠分类", "依次展开分类、选中未知"):
            with self.assertRaises(DesktopError):
                self.router.resolve_local(self.f, sentence)
        for sentence in ("依次展开分类、把缩放调到20吗？", "不要展开分类"):
            self.assertIsNone(self.router.resolve_local(self.f, sentence))
        for f2 in (panel(2, True, 17), panel(2, True, occupied=True), panel(2)):
            task = self.router.resolve_local(self.f, "依次展开分类、把缩放调到20")
            task.choose(self.f)
            task.submitted()
            self.assertIsNone(task.choose(f2))
            self.assertFalse(task.complete)

    def test_directed(self):
        """普通输入、编辑框选区与纯文字滚动不依赖系统焦点。"""
        for words, args in (("在备注中全选", dict(type="key", key="ctrl+a", id=4)),
                            ("在备注中输入“待复核”", dict(type="type", text="待复核", id=4)),
                            ("选中预览", dict(type="select", id=3)),
                            ("分类向下滚动2格", dict(type="scroll", steps=-2, id=1))):
            self.assertEqual(self.router.resolve_local(self.f, words).action, args)
            by_name = dict(args, target=self.f.snapshot.controls[args["id"]-1].name)
            del by_name["id"]
            self.assertEqual(turns.proposal(self.f.snapshot, by_name, autonomous=True).action, args)
        for args, auto in ((dict(type="key", key="home"), True),
                           (dict(type="key", key="ctrl+a", id=4), False),
                           (dict(type="scroll", id=1, steps=-1), False),
                           (dict(type="key", key="enter", id=4), True),
                           (dict(type="select", id=3, target="预览"), True),
                           (dict(type="set_checked", id=3, checked=1), True)):
            with self.assertRaises(DesktopError):
                turns.proposal(self.f.snapshot, args, autonomous=auto)
        with self.assertRaises(DesktopError), patch.object(foreground, "_session", side_effect=AssertionError):
            foreground.execute(self.f.snapshot, dict(type="key", key="ctrl+a", id=4))

    def test_edit_with_static_label(self):
        """Windows 的静态标签与单行编辑框都可能叫“备注”。输入、选区只绑定编辑框。"""
        edit = self.f.snapshot.controls[3]
        label = replace(edit, role=50020, kind="文本", runtime_id=(9,))
        for pair, index in (((label, edit), 3), ((edit, label), 2)):
            snap = replace(self.f.snapshot, controls=(frame(1).snapshot.controls[0], *pair))
            for words, action in (("在备注中全选", dict(type="key", key="ctrl+a")),
                                  ("在备注中输入“待复核”", dict(type="type", text="待复核"))):
                with self.subTest(words=words, index=index):
                    f = replace(self.f, snapshot=snap)
                    self.assertEqual(self.router.resolve_local(f, words).action, dict(action, id=index))
                    proposal = turns.proposal(snap, dict(action, target="备注"), autonomous=True)
                    self.assertEqual(proposal.action, dict(action, id=index))
            with self.assertRaisesRegex(DesktopError, "同名"):
                self.router.resolve_local(replace(self.f, snapshot=snap), "点击备注")

    def test_edit_name_stays_ambiguous(self):
        """多编辑框、未知控件、另一窗口的同名标签不能按名称猜测，唯一目标仍须可操作。"""
        edit = self.f.snapshot.controls[3]
        label = replace(edit, role=50020, runtime_id=(9,))
        duplicate = replace(edit, runtime_id=(10,))
        for other in (duplicate, replace(duplicate, enabled=False), replace(duplicate, role=50030),
                      replace(duplicate, role=50025)):
            snap = replace(self.f.snapshot, controls=(label, edit, other))
            with self.assertRaisesRegex(DesktopError, "同名"):
                self.router.resolve_local(replace(self.f, snapshot=snap), "在备注中全选")
        for unavailable in (replace(edit, enabled=False), replace(edit, runtime_id=())):
            snap = replace(self.f.snapshot, controls=(label, unavailable))
            with self.assertRaises(DesktopError):
                self.router.resolve_local(replace(self.f, snapshot=snap), "在备注中输入“待复核”")
        src, a, b = _pair()
        group = combine(src, (replace(a, controls=(label,)), replace(b, controls=(edit,))), monotonic())
        with self.assertRaisesRegex(DesktopError, "同名"):
            turns.proposal(group, dict(type="key", key="ctrl+a", target="备注"), autonomous=True)

    def test_unique(self):
        """重名、禁用同名都不能由名称指定。"""
        snap = self.f.snapshot
        for enabled in (True, False):
            dup = replace(snap.controls[2], runtime_id=(109,), enabled=enabled)
            with self.assertRaises(DesktopError):
                turns.proposal(replace(snap, controls=snap.controls+(dup,)),
                               dict(type="select", target="预览"), autonomous=True)

    def test_verified(self):
        """未核实时禁止通过别名重试。未退出、陈旧及占用帧均不能提前证明效果。"""
        item = self.router.resolve_local(self.f, "把缩放调到20")
        self.facts.begin("把缩放调到20")
        self.facts.preparing(item)
        ctx = ExecutionContext(item.action_id, Event(), None, collaboration=self.facts)
        ctx.commit()
        self.facts.finished(ctx.accepted())
        self.facts.observe(self.f.snapshot)
        self.facts.observe(panel(2, scale=20, occupied=True).snapshot)
        with self.assertRaises(DesktopError):
            self.facts.guard(replace(item, action=dict(type="click", id=2)))
        after = replace(panel(3, scale=20).snapshot, created=monotonic()+0.01)
        self.assertEqual(self.facts.summary(after)["本轮核验"], {"已满足": 1, "待核实": 0})
        self.facts.guard(item)
        self.facts.begin("新任务：选中预览")
        self.assertNotIn("本轮核验", self.facts.summary(after))

    def test_reobserve(self):
        """坐标拒绝后允许一次新帧决策。已提交、取消与旧回调都不能触发。"""
        snap = replace(self.f.snapshot, image="mock")
        item = turns.proposal(snap, dict(type="click", x=500, y=600), autonomous=True)
        exc = Reobserve("目标不明", reason="missing_control")
        context = ExecutionContext(item.action_id, Event(), None)
        result = context.failed(exc)
        c = Mock(closing=False, generation=8, working=True, deep=None, stop=Event(), pending=None)
        c.native.call = None
        c.session.worklist = None
        c.session.closed = Event()
        c.session.collaboration = self.facts
        c.session.options.autonomous = True
        c.on_message.side_effect = lambda *args: coordination.on_message(c, *args)
        c.action_fence.last = result
        for generation in (7, 8, 8):
            c.on_message(generation, "action_result", (item, result))
        c.session.feed.refresh.assert_called_once()
        c.analyze.assert_called_once()
        with self.assertRaises(DesktopError):
            self.facts.guard(replace(item, action=dict(type="click", x=480, y=620)))
        self.facts.guard(self.router.resolve_local(self.f, "展开分类"))
        context.commit()
        self.assertFalse(context.failed(exc).recovery)
        c.stop.set()
        c.on_message(8, "action_result", (item, result))
        c.analyze.assert_called_once()

    def test_model_contract(self):
        """本机参数命令只通过原话绑定，普通模型与原生工具遵循各自的实际授权。"""
        f = scene()
        params = tool_calls._payload(f, (), "建一个标准圆柱体", [], [], True)["tools"][0]["function"]["parameters"]
        self.assertNotIn("app_blender_cylinder", params["properties"]["type"]["enum"])
        session = Mock(routines=(), after=0, closed=Event(), collaboration=self.facts)
        session.options.operate = session.options.autonomous = True
        session.feed.latest.return_value = f
        gate = Gate(session)
        gate.arm("建一个标准圆柱体")
        self.assertEqual(gate.observe()["原话绑定操作"], "app_blender_cylinder")
        self.assertNotIn("app_blender_cylinder", self.facts.summary(f.snapshot)["专业软件"][0]["可用操作"])
        with self.assertRaises(DesktopError):
            gate.propose(dict(type="click", x=1, y=2, ticket=gate.ticket))

    def test_no_false_success(self):
        """模型擅自宣布完成或对讲解请求动手时，普通和双工入口都不能记作成功。"""
        post = Mock()
        with patch.object(turns.providers, "stream", return_value=iter(['{"type":"done","text":"已经完成。"}'])):
            turns.live(tool_calls.FLASH, self.f, (), "请调整", [], [], "act", Event(), post)
        self.assertIn("没有执行", post.call_args.args[1])
        with patch.object(turns.providers, "stream", return_value=iter(['{"type":"click","id":1}'])):
            with self.assertRaises(DesktopError):
                turns.live(tool_calls.FLASH, self.f, (), "只讲解如何展开", [], [], "act", Event(), post)
        channel = Mock(provider=tool_calls.FLASH, closed=Event(), text_reply=True)
        def simulate(body, reply, stop, deliver):
            """模拟错误完成声明，不能在完成判断之前被朗读。"""
            deliver("chunk", "已完成")
            reply.content, reply.reason = "已完成", "stop"
        channel.request.side_effect = simulate
        post.reset_mock()
        tool_calls.run(self.f, (), "操作", [], [], True, Event(), post, channel=channel)
        self.assertEqual([call.args[0] for call in post.call_args_list], ["chunk", "finish"])
        self.assertTrue(all("没有执行" in call.args[1] for call in post.call_args_list))
