"""在内存中贯通用户指令、动作权限、插件定时器、网格和回执。"""

import sys
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.blender import handler, modeling, nowtime_blender as addon
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.conversation import turns
from nowtime.application.modes.native_tools import Gate
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, DesktopError
from tests.apps.test_blender import state
from tests.support.session_frames import frame


def scene(**updates):
    """合成 5.x 公制场景，单位比例换算后 1 个内部单位为一厘米。"""
    data = state(writable=False, modeling=True, version=[5, 2], ready=True, scale=0.01)
    data.update(updates)
    base = frame(1)
    cap = handler._decode(data)
    return replace(base, snapshot=replace(base.snapshot, capabilities=(cap,), activity=Activity(True)),
                   autonomous=True)


class ModelingTests(TestCase):
    def setUp(self):
        """共用正式装配。"""
        self.router = resolve("actions")

    def test_phrases(self):
        """验证截图原话、参数、精确换算和禁止覆盖。"""
        f = scene()
        first = self.router.resolve_local(f, "建一个圆柱体")
        self.assertEqual(first.action, dict(type=modeling.CYLINDER, radius=1, height=2, segments=32))
        for text in ("不要建一个圆柱体", "建一个圆柱体吗？", "如何建一个圆柱体？", "半径改成20毫米"):
            self.assertIsNone(self.router.resolve_local(f, text))
        model = self.router.resolve_local(f, "请创建圆柱体，直径40毫米，高度3厘米，顶点数16")
        self.assertEqual(model.action, dict(type=modeling.CYLINDER, radius=2, height=3, segments=16))
        for text in ("建圆柱体，半径0", "建球体，半径2，直径3", "建一个圆柱体，顶点数1000",
                     "建球体然后保存", "建球体，脚本", "建立方体，半径5"):
            with self.assertRaises(DesktopError):
                self.router.resolve_local(f, text)
        for fields in (dict(ready=False), dict(mode="EDIT"), dict(version=[5, 0], modeling=False)):
            with self.assertRaisesRegex(DesktopError, "新增基础物体"):
                self.router.resolve_local(scene(**fields), "建一个圆柱体")
        with self.assertRaises(DesktopError):
            self.router.resolve_local(scene(scale=None), "建一个球，半径2米")
        with self.assertRaises(DesktopError):
            turns.proposal(f.snapshot, dict(first.action), autonomous=True)
        with self.assertRaises(DesktopError):
            self.router.bind(ActionRequest(first, True), replace(f.snapshot, activity=Activity(False)))

    def test_native_uses_only_final_user_parameters(self):
        """模型只能选择原话要求的物体；不能换成点击、注入参数或第二次创建。"""
        session = Mock(routines=(), after=0)
        session.closed.is_set.return_value = False
        session.options.operate = session.options.autonomous = True
        session.feed.latest.return_value = scene()
        gate = Gate(session)
        gate.arm("建一个圆柱体，半径3")
        for action in (dict(type="click", id=1), dict(type=modeling.CYLINDER, radius=7),
                       dict(type=modeling.CUBE)):
            with self.assertRaises(DesktopError):
                gate.propose(dict(ticket=gate.observe()["ticket"], **action))
        plan = gate.propose(dict(ticket=gate.observe()["ticket"], type=modeling.CYLINDER))
        self.assertEqual(plan.action["radius"], 3)
        self.assertTrue(plan.direct)
        gate.executed(plan.summary)
        session.feed.latest.return_value = scene()
        with self.assertRaises(DesktopError):
            gate.propose(dict(ticket=gate.observe()["ticket"], type=modeling.CYLINDER))
        gate.arm()
        with self.assertRaises(DesktopError):
            gate.propose(dict(ticket=gate.observe()["ticket"], type=modeling.CYLINDER))

    def test_occupation_precedes_lost_capability(self):
        """用户进入编辑模式导致授权命令消失时，先报告接管。"""
        from nowtime.core.observation import Takeover

        first = scene()
        item = self.router.resolve_local(first, "建圆柱体")
        fresh = replace(first.snapshot, capabilities=(), activity=Activity(True, ((first.snapshot.hwnd, "前台"),)))
        with self.assertRaises(Takeover):
            self.router.bind(ActionRequest(item, True), fresh)

    def test_closed_mesh(self):
        """每条边被相向使用两次，三个物体的网格都闭合。"""
        for text, counts in (("建圆柱体", (64, 34)), ("建立方体", (8, 6)), ("建一个球", (482, 512))):
            spec = modeling.spec(self.router.resolve_local(scene(), text).action)
            points, faces = addon.geometry(spec)
            self.assertEqual((len(points), len(faces)), counts)
            edges = Counter((a, b) for f in faces for a, b in zip(f, f[1:] + f[:1]))
            self.assertTrue(all(edges[b, a] == n == 1 for (a, b), n in edges.items()))
            for bad in (dict(spec, script="x"), dict(spec, shape="unknown"),
                        dict(shape="cube", size=True), dict(shape="sphere", radius=float("nan"))):
                with self.assertRaises(ValueError):
                    addon.geometry(bad)

    def test_mesh_data(self):
        """核实实际坐标与拓扑；同数量但顶点不同必须失败。"""
        data = Mock()
        mesh = data.meshes.new.return_value
        mesh.validate.return_value = False

        def fill(points, edges, faces):
            """执行合成网格写入。"""
            mesh.vertices = [NS(co=p) for p in points]
            mesh.polygons = [NS(vertices=f) for f in faces]

        mesh.from_pydata.side_effect = fill
        obj = data.objects.new.return_value
        obj.data, obj.scale, obj.rotation_euler = mesh, (1, 1, 1), (0, 0, 0)
        obj.select_get.return_value = False
        window = Mock()
        old = window.view_layer.objects.active
        old.mode = "OBJECT"
        window.scene.objects.get.return_value = obj
        spec = dict(shape="cylinder", radius=1, height=2, segments=12)
        self.assertIs(addon.add_mesh(data, window, spec, (7, 8, 9)), obj)
        self.assertIs(window.view_layer.objects.active, old)
        window.scene.collection.objects.link.assert_called_once_with(obj)
        mesh.vertices[0].co = (0, 0, 0)
        self.assertFalse(addon.matches(obj, spec, (7, 8, 9)))
        obj.select_get.return_value = True
        with self.assertRaises(ValueError):
            addon.add_mesh(data, window, spec, (7, 8, 9))
        data.objects.remove.assert_called_once_with(obj, do_unlink=True)

    def scenario(self, *, interrupt=False, wrong=False, editing=False):
        """用同一块内存贯通插件授权及确认，隔离 Blender 数据库和 Win32 句柄。"""
        shared = {}
        channel = Mock()
        channel.locked.side_effect = lambda *_: nullcontext(channel)
        channel.read.side_effect = lambda: shared.copy()

        def publish(data):
            """覆盖整块数据。"""
            shared.clear()
            shared.update(data)

        channel.write.side_effect = publish
        window, area = Mock(), Mock()
        window.scene.objects = {}
        window.scene.session_uid = 5
        window.scene.cursor.location = (0, 0, 0)
        window.scene.library = None
        window.scene.unit_settings = NS(system="METRIC", scale_length=1)
        window.screen.areas = [area]
        window.modal_operators = []
        window.view_layer.objects.active = NS(mode="OBJECT", session_uid=1)
        area.type, area.spaces.active.local_view = "VIEW_3D", None
        bpy = Mock()
        bpy.app.version = (5, 2, 5)
        bpy.context.temp_override.return_value = nullcontext()
        self.enterContext(patch.dict(sys.modules, bpy=bpy))
        self.enterContext(patch.object(addon, "Channel", return_value=channel))
        self.enterContext(patch.object(handler, "Channel", return_value=channel))
        self.enterContext(patch.object(handler, "_verify"))
        self.enterContext(patch.object(addon, "_active", return_value=9))
        self.enterContext(patch.object(addon, "_belongs", side_effect=lambda h: h == 5))
        self.enterContext(patch.object(handler.input_focus, "require_background"))
        self.enterContext(patch.object(handler.input_focus, "current", return_value=handler.input_focus.Routing(9, 0, 0)))
        host = addon.Viewport(window, area, 5, False, modeling=True)
        host.tick()
        snap = replace(scene().snapshot, capabilities=(handler._decode(shared),))
        plan = self.router.resolve_local(replace(scene(), snapshot=snap), "建一个圆柱体")
        obj, req = self.router.bind(ActionRequest(plan, True), snap)
        ctx = ExecutionContext(plan.action_id, Event(), None)

        def create(*args):
            """仅模拟 Blender 的场景数据库与撤销入口。"""
            self.assertEqual(host.pending[0]["shape"], "cylinder")
            vertices, faces = addon.geometry(host.pending[0])
            data = NS(vertices=[NS(co=v) for v in vertices], polygons=[NS(vertices=f) for f in faces], shape_keys=None)
            host.created = NS(session_uid=17, data=data, mode="OBJECT", modifiers=[], parent=None, constraints=[],
                              name="synthetic", location=(0, 0, 0), scale=(1, 1, 1), rotation_euler=(0, 0, 0))
            window.scene.collection.objects.get.return_value = host.created
            window.scene.objects[17] = host.created
            return {"FINISHED"}

        def tick(_):
            """模拟接管、回执损坏或用户停止。"""
            if interrupt:
                return True
            if editing:
                window.view_layer.objects.active.mode = "EDIT"
            host.tick()
            if wrong:
                shared["result"]["id"] = "0" * 32
            return False

        bpy.ops.nowtime.create_mesh.side_effect = create
        ctx.wait = tick
        if interrupt or wrong or editing:
            with self.assertRaises(DesktopError):
                obj.execute(req, ctx)
        else:
            result = obj.execute(req, ctx)
            self.assertEqual(result.effect, "已满足")
            self.assertIn("圆柱体", result.message)
            before = handler._decode(shared)
            self.assertIn(handler.VERIFY, before.commands)
            check = handler.Blender().apply(snap, before, handler.VERIFY, ExecutionContext("check", Event(), None))
            self.assertEqual(check.effect, "已满足")
            window.scene.objects[17].data.vertices[0].co = (9, 9, 9)
            host.tick()
            fresh = handler._decode(shared)
            self.assertGreater(fresh.revision, before.revision)
            with self.assertRaisesRegex(DesktopError, "保留现场"):
                handler.Blender().apply(snap, fresh, handler.VERIFY, ExecutionContext("check", Event(), None))
        host.tick()
        self.assertEqual(bpy.ops.nowtime.create_mesh.call_count, 0 if interrupt or editing else 1)

    def test_receipt(self):
        """回执可核对，空闲采样不能重复建模。"""
        self.scenario()

    def test_changed(self):
        """编辑接管前先拒绝。"""
        self.scenario(editing=True)

    def test_cancel(self):
        """未受理时撤销待执行请求。"""
        self.scenario(interrupt=True)

    def test_wrong_ack(self):
        """即使物体总数增加，回执错误也不算完成。"""
        self.scenario(wrong=True)
