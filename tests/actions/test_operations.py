"""以合成 UIA 提供者测试通用动作、权限和真实回读。"""

from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import background, controls, foreground
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.conversation import turns
from nowtime.application.modes import native_tools
from nowtime.core.observation import DesktopError
from nowtime.core.operations import CONTROLS, REVIEWED
from tests.support.session_frames import frame


class OperationTests(TestCase):
    def setUp(self):
        """用可控的属性变化代替真实输入。"""
        self.snap = frame(1).snapshot
        self.node = Mock(CurrentNativeWindowHandle=0)
        self.node.GetRuntimeId.return_value = (42,)
        self.api = Mock(CurrentMinimum=1, CurrentMaximum=10, CurrentValue=2, CurrentIsReadOnly=False,
                        CurrentCanSelectMultiple=True, CurrentIsSelected=False, CurrentExpandCollapseState=0)
        self.enterContext(patch.object(controls, "pattern", return_value=self.api))
        self.enterContext(patch.object(controls, "safe"))
        self.enterContext(patch.object(controls, "guard"))

    def apply(self, kind, role, **fields):
        """从正式动作契约走到回读，不接受凭提交推定成功。"""
        control = replace(self.snap.controls[0], role=role, runtime_id=(42,), **fields)
        snap = replace(self.snap, controls=(control,))
        args = {"type": kind, "id": 1}
        if kind == "set_range":
            args["value"] = 5
        plan = turns.proposal(snap, args, autonomous=True)
        self.context = ExecutionContext(plan.action_id, Event(), None)
        return controls.set_state(snap, self.node, control, plan.action, self.context)

    def test_confirmed_and_uncertain(self):
        """未变化只记录可能提交，原值冲突不提交。"""
        with self.assertRaisesRegex(DesktopError, "未能核实"):
            self.apply("set_range", 50015, range_value=2)
        self.assertEqual(self.context.submission, "可能已发出")
        self.api.SetValue.side_effect = lambda value: setattr(self.api, "CurrentValue", value)
        self.assertTrue(self.apply("set_range", 50015, range_value=2))
        with self.assertRaises(DesktopError):
            self.apply("set_range", 50015, range_value=2)
        self.assertEqual(self.context.submission, "未发出")

    def test_expand_and_select(self):
        """两种控件各自按可读原值和结果核实。"""
        self.api.Expand.side_effect = lambda: setattr(self.api, "CurrentExpandCollapseState", 1)
        self.api.AddToSelection.side_effect = lambda: setattr(self.api, "CurrentIsSelected", True)
        self.assertTrue(self.apply("expand", 50024, expanded=False))
        self.assertTrue(self.apply("add_selection", 50007, selected=False))
        with self.assertRaises(DesktopError):
            self.apply("collapse", 50003, expanded=None)

    def test_named_control_without_model(self):
        """仅本机照样可以使用新增语义，重名不按顺序猜选。"""
        from nowtime.application.ports.registry import resolve

        router = resolve("actions")
        base = frame(1)
        node = replace(self.snap.controls[0], name="缩放", role=50015, range_value=5)
        snap = replace(self.snap, controls=(node,))
        f = replace(base, autonomous=True, snapshot=snap)
        plan = router.resolve_local(f, "把缩放调到20")
        self.assertEqual(plan.action, {"type": "set_range", "id": 1, "value": 20})
        self.assertIsNone(router.resolve_local(f, "不要把缩放调到20"))
        self.assertIsNone(router.resolve_local(f, "把缩放调到20吗？"))
        tree = replace(node, name="分类", role=50024, expanded=False, range_value=None)
        f = replace(f, snapshot=replace(snap, controls=(tree,)))
        self.assertEqual(router.resolve_local(f, "展开分类").action["type"], "expand")
        with self.assertRaises(DesktopError):
            router.resolve_local(replace(f, snapshot=replace(snap, controls=(tree, tree))), "展开分类")

    def test_routes(self):
        """前台手势不能在后台执行，新增组合键不能自动发送。"""
        tools = native_tools.tools(True, files=True)[1]["parameters"]["properties"]["type"]["enum"]
        self.assertTrue(set(CONTROLS).issubset(tools))
        for kind in REVIEWED:
            self.assertNotIn(kind, tools)
            action = {"type": kind, "id": 1}
            with self.assertRaises(DesktopError):
                turns.proposal(self.snap, action, autonomous=True)
            with self.assertRaises(DesktopError):
                background.execute(self.snap, action)
        self.assertFalse(foreground.auto_allowed(self.snap, {"type": "key", "key": "shift+end"}))
