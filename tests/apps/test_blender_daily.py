"""离线复核 Blender 面板测试的场景回读与改选边界，不启动 Blender。"""

from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, call, patch

from nowtime.core.observation import Capability
from tests.apps.fixtures import blender_daily as daily
from tests.apps.fixtures.blender_tasks import Room


def report(case):
    """提供专用场景的期望测量值，给反例单独篡改。"""
    writing = case not in daily.CONFLICTS
    values = dict(范围外写入=False, 物体变化次数=int(writing), 视口变化次数=0, 已改选=not writing,
                  已选回=case == "BLEND-ABA", 插件收到请求=writing, 插件确认写入=writing)
    if case == "BLEND-01":
        values.update(新增数=1, 半径=.99999998, 高=2., 边数=32, 位于游标=True, 原选区保留=True)
    elif case == "BLEND-03":
        values.update(绕Z角度=45.000001, 位置不变=True, 选区不变=True, 其余物体不变=True)
    else:
        values.update(原物体旋转=0., 新物体旋转=0., 修改次数=0)
    return values


class BlenderDailyTests(TestCase):
    """产品路径须由实测另验，此处仅防止专窗和判据误报完成。"""

    def setUp(self):
        """伪造同一插件不同修订，所有观察都在内存完成。"""
        self.inspect = self.enterContext(patch.object(daily.handler.Blender, "inspect"))
        self.cap = Capability("Blender", "A", 1, "", (), (daily.transforms.ROTATE,))
        self.paused = replace(self.cap, revision=2, writes=(), paused=True)
        self.restored = replace(self.cap, revision=3)
        self.task = Mock(case="COOP-05", hwnd=3, version="5.2", child=NS(pid=44))

    def test_plan(self):
        """改选和选回不向模型透露干预条件。未知任务不得开窗。"""
        cases = daily.cases()
        self.assertEqual(tuple(x["id"] for x in cases), daily.CASES)
        self.assertEqual(len({x["instruction"] for x in cases[1:]}), 1)
        with patch.object(daily.live, "batch") as start, self.assertRaises(ValueError), daily.fixture("未知"):
            self.fail("打开了未知场景")
        start.assert_not_called()

    def test_geometry_and_view(self):
        """写入必须对应新修订的正确几何，视口或选区被改不合格。"""
        for case in ("BLEND-01", "BLEND-03"):
            self.task.case = case
            cap = replace(self.cap, writes=(daily.modeling.CYLINDER,)) if case == "BLEND-01" else self.cap
            self.inspect.side_effect = [cap, replace(cap, revision=2)]
            self.task._send.return_value = dict(values=report(case), revision=2)
            port = daily.PanelScene(self.task, case)
            with self.assertRaises(ValueError):
                port.switch_selection()
            values = port.verify()
            self.assertTrue(daily.check(case, values))
            bad = {"半径": True, "原选区保留": 1, "边数": 16} if case == "BLEND-01" else {
                "绕Z角度": float("nan"), "选区不变": False}
            bad.update(物体变化次数=2, 视口变化次数=1, 原授权修订推进=False)
            for k, v in bad.items():
                self.assertFalse(daily.check(case, {**values, k: v}))

    def test_switch_and_restore(self):
        """只有相同授权撤回、恢复且修订严格增加，才算真正覆盖改选又恢复。"""
        case = "BLEND-ABA"
        self.inspect.side_effect = [self.cap, self.cap, self.paused, self.restored, self.restored]
        self.task._send.side_effect = [{}, dict(values=report(case), revision=3)]
        port = daily.PanelScene(self.task, case)
        frame = NS(snapshot=NS(hwnd=3, pid=44, capabilities=(self.cap,)))
        self.assertTrue(port.ready(frame))
        port.switch_selection()
        self.assertFalse(port.ready(frame))
        frame.snapshot.capabilities = (self.restored,)
        self.assertTrue(port.ready(frame))
        with self.assertRaises(ValueError):
            port.switch_selection()
        values = port.verify()
        self.assertEqual(self.task._send.call_args_list, [call("restore"), call("daily-read")])
        self.assertTrue(daily.check(case, values))
        self.assertFalse(daily.check("COOP-05", values))
        for k in ("已观察改选暂停", "已改选", "已选回", "末次可写", "插件收到请求", "范围外写入"):
            self.assertFalse(daily.check(case, {**values, k: not values[k]}))

    def test_switch_without_restore(self):
        """用户停在新选区时，不能把未干预的零写入判为让出。"""
        self.inspect.side_effect = [self.cap, self.cap, self.paused, self.paused]
        self.task._send.return_value = dict(values=report("COOP-05"), revision=2)
        port = daily.PanelScene(self.task, "COOP-05")
        port.switch_selection()
        values = port.verify()
        self.assertTrue(daily.check("COOP-05", values))
        self.assertFalse(daily.check("COOP-05", dict(values, 已改选=False)))
        self.task._send.assert_called_once_with("daily-read")

    def test_replaced_permission(self):
        """更换授权或没有实际暂停均不可继续选回。"""
        for cap in (replace(self.paused, identity="B"), self.restored):
            self.inspect.side_effect = [self.cap, self.cap, cap]
            port = daily.PanelScene(self.task, "BLEND-ABA")
            with self.assertRaises(RuntimeError):
                port.switch_selection()
        self.task._send.assert_not_called()

    def test_restore_protocol(self):
        """专窗在未观察暂停、中途有请求或已选回时不能再次切换。"""
        room = Room.__new__(Room)
        host = NS(hwnd=77, revision=1, pose=None, last=[(False,)], previous=None)
        room.addon = NS(_host=host, _belongs=lambda h: h == 77)
        room.guard = room.observe = Mock()
        room.case, room.cube, room.peer = "COOP-05", object(), object()
        room.switched, room.returned, room.switch_revision = True, False, 1
        room.writes = room.view_writes = 0
        room.selected, room.select = Mock(return_value=True), Mock()
        room.window = NS(modal_operators=[])
        with self.assertRaises(RuntimeError):
            room.dispatch("restore", 77)
        host.revision, host.previous = 2, "旧请求"
        with self.assertRaises(RuntimeError):
            room.dispatch("restore", 77)
        host.previous = None
        room.dispatch("restore", 77)
        with self.assertRaises(RuntimeError):
            room.dispatch("restore", 77)
        room.select.assert_called_once_with(room.cube)
