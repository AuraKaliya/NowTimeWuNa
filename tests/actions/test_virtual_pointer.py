"""核对虚拟鼠标状态、混合窗口坐标与个人偏好。"""

from tests.support.groups import _pair
import json
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import Mock


from nowtime.adapters.windows import foreground as desktop, workspace
from nowtime.application.conversation import turns
from nowtime.application.actions import pointer as virtual_pointer
from nowtime.adapters.settings import Settings


class PointerTests(unittest.TestCase):
    """使用合成窗口，不访问实际鼠标。"""

    def test_position(self):
        """主窗口和附加窗口分别从拼接图还原真实像素。"""
        src, a, b = _pair()
        group = workspace.combine(src, [a, b], monotonic())
        for i, client in ((0, a), (2, b)):
            pos = virtual_pointer.position(group, group.controls[i].center)
            self.assertEqual(pos.physical, client.controls[0].center)
            self.assertTrue(all(0 <= value <= 1 for value in pos.preview))
        self.assertLess(virtual_pointer.position(a, a.controls[0].center).physical[0], 0)

    def test_release_after_cancel(self):
        """拖动取消时只释放当前虚拟按键，任务之外不再收到位置更新。"""
        _, a, _ = _pair(images=True)
        action = dict(type="drag", x=0, y=0, to_x=1000, to_y=1000)
        plan = turns.Plan(a, action, desktop.describe(a, action))
        post = Mock()
        with self.assertRaises(desktop.DesktopError), virtual_pointer.tracking(plan, post):
            virtual_pointer.progress(0.5, True)
            raise desktop.DesktopError("操作已取消。")
        virtual_pointer.progress(1, False)
        states = [call.args[1] for call in post.call_args_list]
        self.assertEqual([p.pressed for p in states], [False, True, False])
        self.assertEqual(states[1].physical, (-400, 75))
        self.assertEqual(states[2].physical, states[1].physical)

    def test_preferences(self):
        """老配置与无效值默认显示桌面指针，切换后重启保留其余设置。"""
        with tempfile.TemporaryDirectory() as path:
            file = Path(path) / "settings.json"
            cfg = Settings(size=415)
            for mode in virtual_pointer.MODES:
                cfg.pointer_mode = mode
                cfg.save(file)
                self.assertEqual(Settings.load(file).pointer_mode, mode)
            data = json.loads(file.read_text("utf-8"))
            data.pop("pointer_mode")
            for state in (data, dict(data, pointer_mode="unknown")):
                file.write_text(json.dumps(state), "utf-8")
                prefs = Settings.load(file)
                self.assertEqual(prefs.pointer_mode, "desktop")
                self.assertEqual(prefs.size, 415)
