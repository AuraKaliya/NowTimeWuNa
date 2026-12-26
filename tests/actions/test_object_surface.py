"""专业任务的模型入口与原话授权，使用真实插件解析、重绑和合成软件端回执。"""

from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from nowtime.adapters.apps.blender import handler, transforms
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.actions.extensions import Objects
from nowtime.application.actions.object_surface import ObjectSurface, planned_command
from nowtime.application.session import Session, Options
from nowtime.core.observation import Activity, Capability, DesktopError, Frame, Snapshot, Source, Takeover


class SurfaceTests(TestCase):
    """复现旧入口过早解析变换、同一物体重新授权和回执后被修改。"""

    def setUp(self):
        """使用插件自己的变换命令和版本范围，只有实际软件读写在此替代。"""
        self.plugin = handler.Blender()
        self.objects = Objects((self.plugin,))
        self.cap = Capability("Blender", "a"*24, 1, "选中物体", (transforms.ROTATE,),
                              (transforms.ROTATE,), version=(5, 2))
        self.snap = Snapshot(77, "Blender", 3, (0, 0, 220, 130), (), None, monotonic(),
                             activity=Activity(True), capabilities=(self.cap,))
        self.cmd = "把选中的立方体绕 Z 轴旋转 45 度"
        self.words = "逐步规划，" + self.cmd
        self.plugin.inspect = Mock(return_value=self.cap)
        self.plugin.apply_local = Mock(side_effect=self.apply)
        self.stop = Mock(ctx=ExecutionContext("act", Event(), None))
        self.options = Options(Source(77, "Blender", 3, False), operate=True, autonomous=True, progressive=True)

    def apply(self, snapshot, cap, action, context):
        """模拟插件只受理一次并发布回执，随后可注入外部修订。"""
        context.before_write()
        self.plugin.inspect.return_value = replace(cap, revision=2)
        return context.accepted("已核实旋转。", verified=True)

    def test_route(self):
        """专业前缀要留到逐步入口，普通本机原话保持旧处理。"""
        frame = Frame(1, self.snap.created, True, None, "", self.snap, self.snap.rect, autonomous=True)
        session = SimpleNamespace(options=self.options)
        self.assertIsNone(Session.resolve_local(session, frame, self.words))
        self.assertEqual(planned_command(self.words), self.cmd)
        self.assertIsNone(planned_command(self.cmd))
        with self.assertRaises(DesktopError):
            self.objects.parse(frame, self.words)

    def test_one_commit(self):
        """模型不可重写角度或在已核验后再次提交。"""
        surface = ObjectSurface(self.snap, self.cmd, self.objects)
        with self.assertRaises(ValueError):
            surface.perform("execute", "90", self.stop)
        self.plugin.apply_local.assert_not_called()
        surface.perform("execute", "", self.stop)
        surface.verify_answer([])
        self.assertFalse(surface.observe()["actions"])
        with self.assertRaises(ValueError):
            surface.perform("execute", "", self.stop)
        self.plugin.apply_local.assert_called_once()

    def test_new_revision(self):
        """改选又选回后，即使可用命令与原来相同也绝不能提交。"""
        for cap in (replace(self.cap, revision=3), replace(self.cap, yielded=True),
                    replace(self.cap, identity="b"*24), replace(self.cap, paused=True)):
            surface = ObjectSurface(self.snap, self.cmd, self.objects)
            self.plugin.inspect.return_value = cap
            with self.assertRaises(Takeover):
                surface.perform("execute", "", self.stop)
        self.plugin.apply_local.assert_not_called()

    def test_undo_after_receipt(self):
        """回执后如果再次修订，不把新的用户状态当作本次操作已完成。"""
        surface = ObjectSurface(self.snap, self.cmd, self.objects)
        self.plugin.inspect.side_effect = [self.cap, replace(self.cap, revision=3)]
        with self.assertRaises(Takeover):
            surface.perform("execute", "", self.stop)
        with self.assertRaises(ValueError):
            surface.verify_answer([])
        self.plugin.apply_local.assert_called_once()

    def test_canvas_consent(self):
        """本机画布授权应默认关闭且不能扩大到图片外发、跟随或多窗口。"""
        self.assertFalse(self.options.canvas)
        self.assertTrue(replace(self.options, canvas=True).canvas)
        for changes in (dict(progressive=False), dict(operate=False),
                        dict(source=replace(self.options.source, vision=True)),
                        dict(source=replace(self.options.source, follow=True)),
                        dict(source=replace(self.options.source, peers=(Source(3, "另一个", 4, False),)))):
            with self.assertRaises(ValueError):
                replace(self.options, canvas=True, **changes)
