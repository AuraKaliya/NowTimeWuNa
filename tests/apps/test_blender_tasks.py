"""只用内存样本核对实机测试的身份边界与读回判据，不启动 Blender。"""

from types import SimpleNamespace as NS
import subprocess
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from nowtime.adapters.apps.blender import nowtime_blender, transforms
from nowtime.core.observation import DesktopError
from tests.apps.fixtures.blender_tasks import Room, cylinder
from tests.apps.flows import live_blender_tasks as live


class BlenderFixtureTests(TestCase):
    def test_clarification(self):
        """使用产品实际文案校验二选一，提及双方的拒绝、解释或伪完成不能算澄清。"""
        with self.assertRaises(DesktopError) as result:
            transforms.parse("将面前这个立方体转个向", None)
        self.assertTrue(live._asks_which(str(result.exception)))
        with self.assertRaises(DesktopError) as refusal:
            transforms.parse("旋转视角", None)
        for reply in (str(refusal.exception), "已转动物体并改变视角。", "物体还是视角？",
                      "旋转物体，还是更换视角。", "如何解释旋转物体，还是更换视角？",
                      "旋转物体，还是更换视角？已完成。", "更换视角时物体会旋转吗？"):
            with self.subTest(reply=reply):
                self.assertFalse(live._asks_which(reply))

    def test_wrong_pid(self):
        """遇到其它进程的窗口不读取其标题，也不继续构造共享来源。"""
        child = Mock(pid=100)
        child.poll.return_value = None
        task = live.BlenderTask(child, None)
        task.hwnd, task.case = 12, "BLEND-01"
        with (patch.object(live.gui, "IsWindow", return_value=True),
              patch.object(live.win32process, "GetWindowThreadProcessId", return_value=(1, 101)),
              patch.object(live.foreground, "_target") as read):
            with self.assertRaises(RuntimeError):
                task.source()
            read.assert_not_called()

    def test_scope(self):
        """未知任务不得创建进程，各用例授权独立，改选仅限竞争任务。"""
        with patch.object(live, "batch") as start, self.assertRaises(ValueError), live.fixture("unknown"):
            self.fail("未知用例")
        start.assert_not_called()
        task = live.BlenderTask(None, None)
        with patch.object(task, "_send") as send:
            with task.prepare("BLEND-02"):
                with self.assertRaises(ValueError):
                    task.switch_selection()
                send.return_value = {"values": {"写入次数": 0}, "extra": False}
                self.assertFalse(task.verify("已完成")["区分视角与物体"])
                self.assertTrue(task.verify("旋转物体，还是更换视角？")["区分视角与物体"])
            send.assert_called_with("off")
            with self.assertRaises(RuntimeError):
                task.verify()

    def test_geometry(self):
        """独立读回两层网格，单个顶点移位和缺少封口均须被发现。"""
        vertices, faces = nowtime_blender.geometry(dict(shape="cylinder", radius=1, height=2, segments=32))
        mesh = NS(vertices=[NS(co=NS(x=x, y=y, z=z)) for x, y, z in vertices],
                  edges=range(96), polygons=[NS(vertices=f) for f in faces])
        obj = NS(type="MESH", data=mesh, matrix_world=MagicMock())
        obj.matrix_world.to_3x3.return_value.__matmul__.side_effect = lambda v: v
        self.assertEqual(cylinder(obj), (1, 2, 32))
        mesh.vertices[0].co.x = 2
        self.assertEqual(cylinder(obj)[2], 0)
        mesh.vertices[0].co.x = 1
        mesh.polygons.pop()
        self.assertEqual(cylinder(obj)[2], 0)

    def test_transient_writes(self):
        """无关的选区更新不计入写入，改动后复原仍有两次可见变化。"""
        room = Room.__new__(Room)
        room.bpy, room.case = NS(data=NS(filepath="")), "COOP-05"
        room.scene = NS(objects=[NS(session_uid=1, matrix_world=[[1]], type="LIGHT")])
        room.window = NS(scene=room.scene)
        room.last, room.writes, room.edited = room.objects(), 0, set()
        room.observe()
        self.assertEqual(room.writes, 0)
        for value in (2, 1):
            room.scene.objects[0].matrix_world = [[value]]
            room.observe()
        self.assertEqual(room.writes, 2)
        self.assertEqual(room.edited, {1})

    def test_viewport_writes(self):
        """只动视口也算错误写入，视口恢复后仍保留曾经发生的干扰。"""
        room = Room.__new__(Room)
        region = NS(view_rotation=[1, 0, 0, 0], view_location=[0, 0, 0], view_distance=2,
                    view_perspective="PERSP", view_camera_zoom=0, view_camera_offset=[0, 0])
        room.area = NS(spaces=NS(active=NS(region_3d=region, lens=50)))
        room.case = "BLEND-02"
        room.last_view, room.view_writes = room.view(), 0
        room.bpy = NS(data=NS(filepath=""))
        room.cube = NS(session_uid=1, matrix_world=[[1]], type="LIGHT")
        room.scene = NS(objects=[room.cube], cursor=NS(location=[4, 0, 0]))
        room.cursor = tuple(room.scene.cursor.location)
        room.window = NS(scene=room.scene)
        room.layer, room.selected, room.switched = Mock(), Mock(return_value=True), False
        room.before = room.last = room.objects()
        room.writes, room.edited = 0, set()
        self.assertEqual(room.verify(), {"values": {"写入次数": 0}, "extra": False})
        region.view_rotation[0] = 0
        room.observe_view()
        region.view_rotation[0] = 1
        self.assertEqual(room.verify(), {"values": {"写入次数": 2}, "extra": True})
        region.view_distance += 1
        room.observe_view()
        region.view_location[0] = 1
        self.assertEqual(room.verify()["values"]["写入次数"], 4)

    def test_keep_unconfirmed_process(self):
        """连接不明、读取异常、关闭超时都不能强制结束或回收仍在用的目录。"""
        child = Mock()
        child.poll.return_value = None
        task = live.BlenderTask(child, None)
        with patch.object(task, "_send", return_value={"safe": True}) as send:
            self.assertFalse(task.close())
            task.hwnd, task.failed = 12, True
            self.assertFalse(task.close())
            send.assert_not_called()
            task.failed = False
            child.wait.side_effect = subprocess.TimeoutExpired("测试", 8)
            with self.assertRaises(subprocess.TimeoutExpired):
                task.close()
        child.terminate.assert_not_called()
        child.kill.assert_not_called()

    def test_keep_unconfirmed_directory(self):
        """纯内存模拟启动握手超时，握手失败不得回收仍可能被使用的测试目录。"""
        with (patch.object(live, "PROJECT", MagicMock()), patch.object(live.shutil, "which", return_value="模拟"),
              patch.object(live.subprocess, "Popen") as launch,
              patch.object(live.BlenderTask, "connect", side_effect=TimeoutError),
              patch.object(live, "_recycle") as recycle, self.assertRaisesRegex(RuntimeError, "保留现场"),
              live.batch()):
            self.fail("握手失败仍进入测试")
        launch.return_value.terminate.assert_not_called()
        recycle.assert_not_called()

    def test_reused_scene(self):
        """切换文件、前台接管或非授权改动后，退出和下一个任务都不能执行。"""
        room = Room.__new__(Room)
        room.case = None
        room.window = NS(modal_operators=[], scene=1, view_layer=2, screen=NS(areas=[]))
        room.scene, room.layer = 1, 2
        room.area = NS(type="VIEW_3D")
        room.window.screen.areas.append(room.area)
        room.bpy = NS(data=NS(filepath="外部工程", scenes=[1]),
                      context=NS(window_manager=NS(windows=[room.window])))
        room.addon = NS(_belongs=lambda hwnd: hwnd == 12, _active=Mock(return_value=12), _host=None)
        room.saved, room.snapshot, room.reset = "原场景", Mock(return_value="已变动"), Mock()
        with self.assertRaises(RuntimeError):
            room.dispatch("quit", 12)
        room.bpy.data.filepath = ""
        with self.assertRaises(RuntimeError):
            room.dispatch("quit", 12)
        room.snapshot.assert_not_called()
        room.addon._active.return_value = 55
        for command in ("quit", "BLEND-01"):
            with self.assertRaises(RuntimeError):
                room.dispatch(command, 12)
        room.reset.assert_not_called()
        room.snapshot.return_value = room.saved
        self.assertEqual(room.dispatch("quit", 12), {"safe": True})
