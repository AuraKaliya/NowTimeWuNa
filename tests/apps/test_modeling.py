"""在内存中贯通用户指令、动作权限、插件定时器、网格和回执。"""

import math
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from threading import Event
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.blender import handler, modeling, nowtime_blender as addon, transforms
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
        for text in ("建一个标准圆柱体", "创建一个标准的圆柱体", "添加默认圆柱体",
                     "麻烦帮我在 Blender 里新建一个常规的圆柱", "建一个圆柱体，使用默认参数", "按默认参数创建圆柱体"):
            with self.subTest(text=text):
                self.assertEqual(self.router.resolve_local(f, text).action, first.action)
        for text in ("建一个标准圆柱体，再向右移动", "建一个圆柱体，使用默认参数并保存",
                     "创建一个红色的圆柱体", "建一个圆锥体"):
            with self.assertRaises(DesktopError):
                self.router.resolve_local(f, text)
        with self.assertRaisesRegex(DesktopError, "新增基础物体"):
            self.router.resolve_local(scene(modeling=False), "建一个标准圆柱体")
        with self.assertRaisesRegex(DesktopError, "视角"):
            self.router.resolve_local(f, "将面前这个立方体转个向")
        with self.assertRaisesRegex(DesktopError, "变换"):
            self.router.resolve_local(f, "把选中的立方体绕Z轴旋转45度")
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
        session.feed.latest.return_value = replace(scene(), created=session.after + 0.001)
        self.assertNotIn("ticket", gate.observe())
        with self.assertRaises(DesktopError):
            gate.propose(dict(ticket="", type=modeling.CYLINDER))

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


class TransformTests(TestCase):
    """使用真实授权、分流、插件操作符和核验代码，替换 Blender 数据、矩阵转换和系统输入。"""

    rotate = "把选中的立方体绕 Z 轴旋转 45 度"

    def setUp(self):
        """构造唯一选中、无父子关系的基础物体与可推进的共享区定时器。"""
        self.router = resolve("actions")
        self.shared = {}
        channel = Mock()
        channel.locked.side_effect = lambda *_: nullcontext(channel)
        channel.read.side_effect = lambda: deepcopy(self.shared)

        def publish(data):
            """模拟真实通道的值复制和整块覆盖。"""
            self.shared.clear()
            self.shared.update(deepcopy(data))

        channel.write.side_effect = publish
        self.window, self.area = window, area = Mock(), Mock()
        window.scene.session_uid = 1
        window.scene.library = None
        window.scene.unit_settings = NS(system="METRIC", scale_length=0.01)
        window.screen.areas = [area]
        window.modal_operators = []
        area.type, area.spaces.active.local_view = "VIEW_3D", None
        points, faces = addon.geometry(dict(shape="cube", size=2))
        mesh = NS(session_uid=3, vertices=[NS(co=p) for p in points], polygons=[NS(vertices=p) for p in faces],
                  edges=range(12), shape_keys=None)
        self.obj = NS(session_uid=2, type="MESH", mode="OBJECT", data=mesh, users_scene=(window.scene,),
                      select_get=Mock(return_value=True), visible_get=Mock(return_value=True), hide_select=False,
                      location=[0, 0, 0], rotation_euler=[0, 0, 0], scale=[1, 1, 1], rotation_mode="XYZ",
                      modifiers=[], parent=None, children=[], constraints=[], library=None, override_library=None,
                      animation_data=None, lock_location=[], lock_rotation=[], lock_scale=[],
                      delta_location=[], delta_rotation_euler=[], delta_scale=[1, 1, 1])

        class Objects(list):
            """带活动物体的视图层。"""

        window.scene.objects = window.view_layer.objects = Objects([self.obj])
        window.view_layer.objects.active = self.obj
        bpy = Mock()
        bpy.types.Operator = bpy.types.Panel = object
        bpy.app.version = (5, 2, 5)
        bpy.context.temp_override.return_value = nullcontext()

        def matrix(rows):
            """测试夹具只把 Z 轴的旋转矩阵还原为弧度，避免依赖 mathutils。"""
            z = math.atan2(rows[1][0], rows[0][0])
            return NS(to_euler=lambda *_: [0, 0, z])

        self.enterContext(patch.dict(sys.modules, bpy=bpy, mathutils=NS(Matrix=matrix)))
        self.enterContext(patch.object(addon, "Channel", return_value=channel))
        self.enterContext(patch.object(handler, "Channel", return_value=channel))
        self.enterContext(patch.object(handler, "_verify"))
        self.front = self.enterContext(patch.object(addon, "_active", return_value=9))
        self.inputs = self.enterContext(patch.object(addon, "_api")).return_value

        def routing(_, address):
            """只模拟 Win32 返回的句柄，绝不采集当前用户桌面。"""
            address._obj.active = 9
            return True

        self.inputs.side_effect = routing
        self.enterContext(patch.object(addon, "_belongs", side_effect=lambda h: h == 5))
        self.enterContext(patch.object(handler.input_focus, "require_background"))
        self.enterContext(patch.object(handler.input_focus, "current", return_value=handler.input_focus.Routing(9, 0, 0)))
        self.enterContext(patch.object(addon, "_classes", ()))
        self.host = addon.Viewport(window, area, 5, False, transform=True)
        self.enterContext(patch.object(addon, "_host", self.host))
        addon.register()
        self.context = NS(window=window, window_manager=NS(windows=[window]))
        op = next(cls for cls in addon._classes if cls.bl_idname == "nowtime.transform_selection")
        self.write = bpy.ops.nowtime.transform_selection
        self.write.side_effect = lambda *_: op().execute(self.context)
        self.host.tick()

    def frame(self):
        """每轮均从最新插件快照重建授权。"""
        base = scene()
        return replace(base, snapshot=replace(base.snapshot, capabilities=(handler._decode(self.shared),)))

    def run_command(self, words, *, before=None, after=None, stop=False):
        """推进控制器请求，模拟主线程响应时的用户切换或回执变化。"""
        f = self.frame()
        plan = self.router.resolve_local(f, words)
        executor, request = self.router.bind(ActionRequest(plan, True), f.snapshot)
        context = ExecutionContext(plan.action_id, Event(), None)

        def pump(_):
            """按顺序触发现场变化、主线程操作与回执采样。"""
            if stop:
                return True
            if before:
                before()
            self.host.tick()
            if after:
                after()
            return False

        context.wait = pump
        return executor.execute(request, context)

    def test_transform_and_read(self):
        """从原始中文口令到操作符写入、目标回读，不能重复、选中或保存物体。"""
        result = self.run_command(self.rotate)
        self.assertEqual(result.effect, "已满足")
        self.assertAlmostEqual(self.obj.rotation_euler[2], math.pi / 4)
        self.run_command("将选中物体沿 X 轴移动 -20 毫米")
        self.assertEqual(self.obj.location, [-2, 0, 0])
        self.run_command("将选中物体缩放到原来的 2 倍")
        self.assertEqual(self.obj.scale, [2, 2, 2])
        self.host.tick()
        read = self.run_command("检查选中物体")
        self.assertIn("45 度", read.message)
        self.assertIn("-2、0、0", read.message)
        self.assertIn("2、2、2", read.message)
        self.assertEqual(self.write.call_count, 3)
        self.assertIs(self.window.view_layer.objects.active, self.obj)

    def test_rotations_fix_world_axis_and_origin(self):
        """已有朝向下按世界轴转动，姿态等价按矩阵判断。"""
        before = self.shared["pose"]
        before["angles"][2] = math.pi / 2
        for axis, expected in (("X", [0, -math.pi / 2, math.pi / 2]), ("Y", [math.pi / 2, 0, math.pi / 2]),
                               ("Z", [0, 0, -math.pi])):
            change = dict(kind="rotate", axis=axis, cube=True, value=90)
            self.assertTrue(addon.transformed(before, dict(before, angles=expected), change))
            self.assertFalse(addon.transformed(before, dict(before, angles=expected, uid=12), change))
            self.assertFalse(addon.transformed(before, dict(before, angles=expected, location=[1, 0, 0]), change))

    def test_permissions(self):
        """只读选中物体与新增物体的授权均不能编辑现有物体。"""
        read = addon.Viewport(self.window, self.area, 5, False, selection=True)
        read.tick()
        self.assertIn("欧拉角", self.run_command("查看选中物体的旋转角度").message)
        for f in (scene(), self.frame()):
            with self.assertRaisesRegex(DesktopError, "变换权限"):
                self.router.resolve_local(f, self.rotate)
        with self.assertRaisesRegex(DesktopError, "新增基础物体"):
            self.router.resolve_local(self.frame(), "建一个标准圆柱体")
        with self.assertRaises(ValueError):
            addon.Viewport(self.window, self.area, 5, False, modeling=True, transform=True)
        self.write.assert_not_called()

    def test_parameters(self):
        """含糊、越界、复合和模型指定的变换不会进入执行。"""
        f = self.frame()
        with self.assertRaisesRegex(DesktopError, "视角"):
            self.router.resolve_local(f, "将面前这个立方体转个向")
        for words in ("旋转选中物体", "把选中物体绕Z轴旋转720度", "将选中物体缩放到0倍",
                      self.rotate + "然后保存", "把选中物体沿X轴移动0", "旋转视角"):
            with self.assertRaises(DesktopError):
                self.router.resolve_local(f, words)
        for words in ("不要" + self.rotate, "怎么" + self.rotate + "？"):
            self.assertIsNone(self.router.resolve_local(f, words))
        plan = self.router.resolve_local(f, self.rotate)
        self.assertNotIn(transforms.ROTATE, handler.Blender.reusable)
        with self.assertRaises(DesktopError):
            turns.proposal(f.snapshot, dict(plan.action), autonomous=True)
        for extra in (dict(script=""), dict(angle=1), dict(value=True), dict(value=float("nan")), dict(axis="XZ")):
            with self.assertRaises(ValueError):
                addon.validate_transform({**transforms.spec(plan.action), **extra})
        for extra in (dict(ready=1), dict(transform=False), dict(modeling=True), dict(writable=True),
                      dict(pose=dict(self.shared["pose"], angles=[0, float("inf"), 0]))):
            with self.assertRaises(DesktopError):
                handler._decode({**self.shared, **extra})

    def test_same_authorization_became_paused(self):
        """写权限在计划后暂停时报告已让出，不把用户接管误报为没有安装插件。"""
        from nowtime.core.observation import Takeover

        f = self.frame()
        plan = self.router.resolve_local(f, self.rotate)
        original = f.snapshot.capabilities[0]
        paused = replace(original, revision=original.revision + 1, paused=True, writes=(), commands=())
        new = replace(f.snapshot, capabilities=(paused,))
        with self.assertRaisesRegex(Takeover, "已让出"):
            self.router.bind(ActionRequest(plan, True, True), new)
        self.write.assert_not_called()

    def test_active_object_changed(self):
        """即使仅选中一个物体，授权依然不可跟随另一个同形物体。"""
        with self.assertRaises(DesktopError):
            self.run_command(self.rotate, before=lambda: setattr(self.obj, "session_uid", 42))
        self.assertIsNone(self.shared["pose"])
        self.assertFalse(handler._decode(self.shared).writes)
        self.write.assert_not_called()

    def test_changed_baseline(self):
        """未发出到 Blender 操作符前，用户已自行移动了立方体。"""
        with self.assertRaises(DesktopError):
            self.run_command(self.rotate, before=lambda: self.obj.location.__setitem__(0, 5))
        self.write.assert_not_called()
        self.assertEqual(self.obj.location[0], 5)

    def test_precommit_focus(self):
        """按下最终确认前用户重新激活了窗口。"""
        self.front.side_effect = [9, 5]
        with self.assertRaises(DesktopError):
            self.run_command(self.rotate)
        self.assertEqual(self.write.call_count, 1)
        self.assertEqual(self.obj.rotation_euler[2], 0)

    def test_precommit_capture(self):
        """前台仍为其它窗口，用户鼠标捕获已归目标窗口时同样让出。"""
        def captured(_, address):
            """合成最后提交点的鼠标捕获。"""
            address._obj.active, address._obj.capture = 9, 5
            return True

        self.inputs.side_effect = captured
        with self.assertRaises(DesktopError):
            self.run_command(self.rotate)
        self.write.assert_called_once()
        self.assertEqual(self.obj.rotation_euler[2], 0)

    def test_cancellation(self):
        """撤销未受理的请求。"""
        with self.assertRaises(DesktopError):
            self.run_command(self.rotate, stop=True)
        self.host.tick()
        self.write.assert_not_called()

    def test_wrong_result(self):
        """布尔成功回执无法覆盖实际变换不匹配。"""
        with self.assertRaisesRegex(DesktopError, "未核实"):
            self.run_command(self.rotate, after=lambda: self.shared["pose"]["angles"].__setitem__(2, 0))
        self.write.assert_called_once()

    def test_select_single_cube(self):
        """非立方体、多个物体、锁定、编辑或动画驱动都不能按原要求操作。"""
        self.obj.data.vertices[0].co = (1, 2, 3)
        self.host.tick()
        with self.assertRaisesRegex(DesktopError, "立方体"):
            self.run_command(self.rotate)
        for attr, value in (("mode", "EDIT"), ("lock_rotation", [True]), ("animation_data", True),
                            ("children", [True]), ("parent", True), ("constraints", [True])):
            with patch.object(self.obj, attr, value):
                self.host.tick()
                self.assertFalse(handler._decode(self.shared).writes)
        self.window.view_layer.objects.append(NS(select_get=lambda **_: True))
        self.host.tick()
        self.assertIsNone(self.shared["pose"])
        self.write.assert_not_called()
