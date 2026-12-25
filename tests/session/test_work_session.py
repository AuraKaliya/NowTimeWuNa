"""离线核对工作桌面的进程边界，不打开窗口或连接子会话。"""

from unittest import TestCase

from nowtime.paths import PATHS, active_paths, work_paths


class WorkSessionTests(TestCase):
    def test_separate(self):
        """主桌面保持原状，工作桌面只复用模型和安装组件。"""
        self.assertIs(active_paths(PATHS, []), PATHS)
        work = work_paths(PATHS, "7", 7, 1)
        self.assertEqual(work.models, PATHS.models)
        for field in ("data", "cache", "instance"):
            self.assertNotEqual(getattr(work, field), getattr(PATHS, field))
            self.assertNotEqual(getattr(work, field), getattr(work_paths(PATHS, "8", 8, 1), field))

    def test_fails_closed(self):
        """拒绝主桌面、过期编号和无法确认的会话。"""
        for args in (("7", 7, 7), ("7", 8, 1), ("7", 7, 0xFFFFFFFF), ("0", 0, 1), ("../7", 7, 1)):
            with self.assertRaises(ValueError):
                work_paths(PATHS, *args)
        with self.assertRaises(ValueError):
            active_paths(PATHS, ["--work-session"])
