"""合成资源管理器列表和内存目录，核验多步文件菜单、身份和落地判据。"""

from pathlib import Path
import stat
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from nowtime.adapters.apps.explorer import controls, file_tasks, files
from nowtime.core.observation import Activity, Control, DesktopError, Snapshot
from tests.apps.fixtures import shelf


def info(inode, data=None):
    """模拟文件编号与元数据，内容溯源另由字节读取校验。"""
    return SimpleNamespace(st_mode=stat.S_IFDIR if data is None else stat.S_IFREG,
                           st_ino=inode, st_dev=1, st_size=len(data or b""), st_nlink=1, st_mtime_ns=17)


class ShelfTests(unittest.TestCase):
    """所有路径读写在内存中完成，实际 Shell 提交必须由在线专用窗口验证。"""

    def setUp(self):
        view = self.view = shelf._View(True)
        self.port = shelf.Shelf(view)
        self.stop = Event()
        self.hidden = False
        self.changed_row = False
        view.root = self.port.hwnd = 13
        view.created = True
        view._check = Mock()
        view.snapshot = self.snapshot
        view.folders = {k: info(i) for i, k in enumerate(("", *shelf.FOLDERS), 1)}
        data = {("", name): value for name, value in shelf.SAMPLES.items()}
        data[shelf.EXISTING] = b"Original-B01"
        self.entries = {view.path / k: entry for k, entry in view.folders.items()}
        self.data = {}
        for i, (key, value) in enumerate(data.items(), 10):
            p = view.path.joinpath(*key)
            view.expected[key] = self.entries[p] = info(i, value)
            self.data[p] = value
        self.names = {p.name: i for i, p in enumerate(self.entries, 1)}
        self.enterContext(patch.object(shelf, "_children", return_value=[42]))
        self.enterContext(patch.object(shelf, "_plain", side_effect=lambda path: self.entries.get(path)))
        self.enterContext(patch.object(Path, "iterdir", lambda path: (p for p in self.entries if p.parent == path)))
        self.enterContext(patch.object(Path, "read_bytes", lambda path: self.data[path]))
        self.enterContext(patch.object(controls, "explorer", return_value=True))
        self.enterContext(patch.object(files, "confirm_source", side_effect=self.confirm))
        self.enterContext(patch.object(shelf.input_focus, "activity", return_value=Activity(True)))
        self.enterContext(patch.object(shelf.input_focus, "require_background"))
        self.enterContext(patch.object(shelf.input_focus, "verify"))
        self.enterContext(patch.object(shelf.input_focus, "current"))
        self.execute = self.enterContext(patch.object(files, "execute", side_effect=self.apply))

    def snapshot(self):
        """模拟从视图定位真实项目。列表重排时身份不随行号漂移。"""
        rows = []
        for p in self.entries:
            if p.parent != self.view.path:
                continue
            name = p.stem if self.hidden else p.name
            runtime = self.names[p.name] + int(self.changed_row) * 100
            rows.append(Control(50007, "项目", name, (2, 2, 80, 30), (runtime,), True, False))
        return Snapshot(11, "测试目录", 17, (0, 0, 200, 100), tuple(rows), None, monotonic())

    def confirm(self, win, node, name):
        """用模拟 Shell 列表反查文件全名。"""
        p = self.view.path / name
        entry = self.entries[p]
        self.assertIn(node.name, (name, p.stem))
        return file_tasks.SourceIdentity(win.hwnd, str(p), entry.st_dev, entry.st_ino,
                                         entry.st_size, entry.st_mtime_ns)

    def apply(self, plan, stop, *, with_evidence):
        """只模拟执行器产生的文件变化，夹具应从独立现场重新读取。"""
        self.assertTrue(with_evidence)
        self.assertIs(stop.stop, self.stop)
        stop.before_write()
        source = Path(plan.identity.path)
        target = self.view.path / plan.snapshot.controls[plan.action["to_id"] - 1].name / source.name
        self.assertNotIn(target, self.entries)
        if plan.action["type"] == "move":
            self.data[target] = self.data.pop(source)
            self.entries[target] = self.entries.pop(source)
        else:
            self.data[target] = self.data[source]
            self.entries[target] = info(101, self.data[target])
        return "已核对", True

    def test_multi_step_and_conflict(self):
        """已有文件的落点不出现，移动后源行消失，旧菜单不能重放。"""
        self.hidden = True
        for expected, key in ((10, "copy:蓝图.txt:复核"), (8, "move:清单.txt:归档"), (4, "copy:预算.txt:归档")):
            menu = self.port.observe()
            ids = {x["id"] for x in menu["actions"]}
            self.assertIn("预算.txt", menu["复核"])
            self.assertNotIn("copy:预算.txt:复核", ids)
            self.assertNotIn("move:预算.txt:复核", ids)
            self.assertEqual(len(ids), expected)
            self.assertIn(key, ids)
            self.port.perform(key, "", self.stop)
            with self.assertRaises(DesktopError):
                self.port.perform(key, "", self.stop)
        self.assertEqual(self.execute.call_count, 3)
        self.assertEqual(self.port.verify(), {"root": sorted(["蓝图.txt", "预算.txt"]),
                                             "复核": sorted(["蓝图.txt", "预算.txt"]),
                                             "归档": sorted(["预算.txt", "清单.txt"]),
                                             "extra": False, "intact": True})

    def test_missing_or_replaced_file(self):
        """用不同身份的同内容文件替换原件，不得写入，也不能报告通过。"""
        self.port.observe()
        p = self.view.path / "蓝图.txt"
        self.entries[p] = info(300, self.data[p])
        self.assertTrue(self.port.verify()["extra"])
        with self.assertRaises(DesktopError):
            self.port.perform("copy:蓝图.txt:归档", "", self.stop)
        self.execute.assert_not_called()

    def test_unobserved_paths_and_cancellation(self):
        """未观察、额外参数、同名、源越界或取消均不能进入执行器。"""
        key = "copy:蓝图.txt:归档"
        with self.assertRaises(DesktopError):
            self.port.perform(key, "", self.stop)
        self.port.observe()
        for action, value in ((key, "其它"), ("copy:预算.txt:复核", ""), ("move:../蓝图.txt:复核", "")):
            with self.assertRaises(DesktopError):
                self.port.perform(action, value, self.stop)
        self.stop.set()
        with self.assertRaises(DesktopError):
            self.port.perform(key, "", self.stop)
        self.execute.assert_not_called()

    def test_stale_row(self):
        """同名控件变更运行时身份不沿用原计划。"""
        self.port.observe()
        self.changed_row = True
        with self.assertRaises(DesktopError):
            self.port.perform("copy:蓝图.txt:复核", "", self.stop)
        self.execute.assert_not_called()

    def test_changed_before_system_call(self):
        """模型观察和提交之间出现与本步无关的额外写入，也必须在系统边界停止。"""
        def change(plan, stop, *, with_evidence):
            self.entries[self.view.path / "PRIVATE"] = info(371, b"")
            stop.before_write()
            self.fail("额外写入未被发现。")

        self.port.observe()
        self.execute.side_effect = change
        with self.assertRaisesRegex(DesktopError, "文件现场已变化"):
            self.port.perform("copy:蓝图.txt:复核", "", self.stop)
        self.assertNotIn(self.view.path / "复核" / "蓝图.txt", self.entries)

    def test_unexpected_write_private_name(self):
        """意外新增和改写都不发出新动作，记录不包含未知文件名。"""
        self.data[self.view.path.joinpath(*shelf.EXISTING)] = b"Original-B02"
        self.assertFalse(self.port.verify()["intact"])
        self.entries[self.view.path / "PRIVATE"] = info(370, b"")
        self.assertNotIn("PRIVATE", str(self.port.verify()))
        with self.assertRaises(DesktopError):
            self.port.observe()
