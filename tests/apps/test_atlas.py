"""以独立进程读数核对通用窗口操作，不访问系统桌面。"""

from unittest import TestCase
from unittest.mock import Mock

from tests.session.flows.daily_checks import _atlas


class ProjectTests(TestCase):
    def test_independent_evidence(self):
        """操作轨迹和界面实测都要指向用户点名的同一张工单。"""
        path = ["工单目录", "工单列表", "SY-5268", "交付目录", "交付清单详情"]
        actual = dict(path=path, layout=1, activations=0, code="交付码 QX-7249", file="附件 预算.txt")
        host = Mock()

        def read(target=1, steps=path, **change):
            """模拟走错对象、意外激活或未能独立确认的最后一步。"""
            host.send.return_value = dict(actual, **change)
            rows = [{"操作": f"查看按钮「{label}」", "回读": {"控件": []}, "值": ""} for label in steps]
            return _atlas(host, rows, dict(source="orders", target=target))

        self.assertTrue(read()["found"])
        host.send.assert_called_once_with("read")
        self.assertFalse(read(target=0)["found"])
        self.assertFalse(read(steps=path[:-1])["found"])
        self.assertFalse(read(activations=1)["found"])
        self.assertFalse(read(path=path + path[-1:])["found"])

    def test_wrong_version_and_inconsistent_readback(self):
        """读到交付码也不能用草稿、相似项目或错位读数代替指定版本。"""
        from tests.actions.benchmark import library
        from tests.session.flows.daily_checks import verify
        from tests.session.test_daily_checks import _sample

        task = next(t for t in library("TASK-002")["tasks"] if t["id"] == "LOOK-03")
        for index, other in ((1, "相邻分类"), (2, "另一项目"), (3, "草稿版详情")):
            args = _sample(task)
            args[1]["资料"].send.return_value["path"][index] = other
            args[2][index]["操作"] = f"查看按钮「{other}」"
            self.assertFalse(verify(*args)[0])
        args = _sample(task)
        args[1]["资料"].send.return_value["file"] = "附件 蓝图.txt"
        self.assertFalse(verify(*args)[0])
