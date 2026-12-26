"""仅用可控 Shell 绑定和专用文件，验证移动后的控件重排与交付核验。"""

from contextlib import nullcontext
from dataclasses import replace
import os
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.explorer import organize as app
from nowtime.core.observation import Activity, Control, DesktopError, FrameMoved, Snapshot, Takeover


class OrganizeTests(TestCase):
    """删除当前行后，不同的文件可能收到这个行号，不能把它当作文件身份。"""

    def setUp(self):
        """控件显示隐藏扩展名，Shell 返回完整路径。文件复制、移动和读数走实际文件系统。"""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.names = ["复核", "归档", "蓝图.txt", "预算.txt", "清单.txt"]
        for name in self.names:
            path = self.root / name
            if path.suffix:
                path.write_bytes(name.encode())
            else:
                path.mkdir()
        self.pane = 88
        self.stop = Event()
        self.enterContext(patch.object(app.controls, "explorer", return_value=True))
        self.enterContext(patch.object(app.controls, "apartment", side_effect=lambda _: nullcontext()))
        self.enterContext(patch.object(app.foreground, "_session", side_effect=nullcontext))
        self.enterContext(patch.object(app.foreground, "foreground_root", return_value=77))
        self.enterContext(patch.object(app.input_focus, "activity", return_value=Activity(True)))
        self.enterContext(patch.object(app.input_focus, "require_background"))
        self.enterContext(patch.object(app.input_focus, "current"))
        self.enterContext(patch.object(app.input_focus, "verify"))
        self.enterContext(patch.object(app.files, "_notify_directories"))
        self.read = self.enterContext(patch.object(app.foreground, "_observe", side_effect=self.snapshot))
        self.resolve = self.enterContext(patch.object(app.files, "_entry", side_effect=self.entry))
        self.write = self.enterContext(patch.object(app.files, "execute", wraps=app.files.execute))
        words = "把蓝图.txt复制到复核，把预算.txt移动到归档，把清单.txt复制到归档。"
        self.port = app.FileSurface(self.snapshot(), words, self.stop)

    def snapshot(self, *args, **kwargs):
        """运行时标识与行位置相关，移动预算后，清单会占用预算的旧编号。"""
        names = [n for n in self.names if (self.root / n).exists()]
        rows = tuple(Control(50007, "项目", Path(name).stem, (10, 20*i, 70, 20*i+15), (1, i),
                             True, False, selected=False) for i, name in enumerate(names))
        return Snapshot(88, "测试视图", 99, (0, 0, 240, 200), rows, None, monotonic())

    def entry(self, api, snap, node, stop, **kwargs):
        """只有可见项目有 Shell 身份。来源目录、活动标签和实际文件身份分别核对。"""
        path = self.root / next(n for n in self.names if Path(n).stem == node.name)
        return Mock(pane=self.pane, folder=self.root, path=path, identity=path.lstat())

    def act(self, n):
        """通过实际候选动作和授权顺序提交。"""
        label = ("复制蓝图.txt至复核", "移动预算.txt至归档", "复制清单.txt至归档")[n]
        key, = [item["id"] for item in self.port.observe()["actions"] if item["label"] == label]
        self.port.authorize(key, "")
        self.port.perform(key, "", self.stop)
        return key

    def test_refresh_after_move(self):
        """复制、移动、再复制，项目重排后的新标识只能来自同一个受信 Shell 视图。"""
        self.act(0)
        self.act(1)
        self.act(2)
        self.assertFalse(self.port.observe()["actions"])
        self.assertEqual(self.write.call_count, 3)
        self.assertFalse((self.root / "预算.txt").exists())
        for folder, name in (("复核", "蓝图.txt"), ("归档", "预算.txt"), ("归档", "清单.txt")):
            self.assertEqual((self.root / folder / name).read_bytes(), name.encode())

    def test_refresh_only_reads(self):
        """旧帧、控件暂时失效和重排后的新帧只会引发读取，不能再次移动。"""
        self.act(0)
        stale = self.snapshot()
        key = self.act(1)
        self.read.side_effect = [stale, FrameMoved("变动"), self.snapshot()]
        self.resolve.reset_mock()
        self.port.observe()
        self.assertEqual(self.resolve.call_count, 4)
        with self.assertRaises(DesktopError):
            self.port.perform(key, "", self.stop)
        self.assertEqual(self.write.call_count, 2)

    def test_unexplained_reorder(self):
        """尚未有已核实动作时，拒绝仅名称相同但运行时身份已变的控件。"""
        self.names.reverse()
        with self.assertRaises(Takeover):
            self.port.observe()
        self.write.assert_not_called()

    def test_active_tab_replaced(self):
        """同一目录在另一标签重开，即使所有行编号相同也必须停止。"""
        self.act(0)
        self.pane += 1
        with self.assertRaises(Takeover):
            self.port.observe()
        self.write.assert_called_once()

    def test_different_parent(self):
        """刷新时来自另一窗口的同名 Shell 项不能替代此前的授权目录。"""
        self.act(0)
        self.resolve.side_effect = None
        self.resolve.return_value = Mock(pane=self.pane, folder=self.root / "复核", path=self.root / "复核" / "蓝图.txt")
        with self.assertRaises(Takeover):
            self.port.observe()
        self.write.assert_called_once()

    def test_replaced_row(self):
        """目录路径与文件内容不变，实际源文件被同名文件替换，拒绝继续。"""
        self.act(0)
        path = self.root / "预算.txt"
        path.rename(self.root / "旧预算.txt")
        path.write_bytes(path.name.encode())
        with self.assertRaises(Takeover):
            self.port.observe()
        self.write.assert_called_once()

    def test_changed_bytes(self):
        """交付后即便大小和修改时间相同，核对文件内容仍应发现更改。"""
        self.act(0)
        path = self.root / "复核" / "蓝图.txt"
        before = path.stat()
        path.write_bytes(b"0" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(Takeover):
            self.port.observe()
        self.write.assert_called_once()

    def test_conflict_before_commit(self):
        """动作规划后出现同名对象不提交，保证旧内容仍存在。"""
        key = self.port.observe()["actions"][0]["id"]
        conflict = self.root / "复核" / "蓝图.txt"
        conflict.write_bytes(b"do not replace")
        with self.assertRaises(Takeover):
            self.port.perform(key, "", self.stop)
        self.write.assert_not_called()
        self.assertEqual(conflict.read_bytes(), b"do not replace")

    def test_quoted_folder_is_literal(self):
        """从复合指令重建动作时，目标名的感叹号不能变成句尾符号。"""
        self.names.append("归档!")
        (self.root / "归档!").mkdir()
        words = "把蓝图.txt移动到「归档!」，然后把预算.txt复制到复核。"
        port = app.FileSurface(self.snapshot(), words, self.stop)
        key = port.observe()["actions"][0]["id"]
        port.authorize(key, "")
        port.perform(key, "", self.stop)
        self.write.assert_called_once()
        self.assertEqual((self.root / "归档!" / "蓝图.txt").read_bytes(), "蓝图.txt".encode())
        self.assertFalse((self.root / "归档" / "蓝图.txt").exists())

    def test_rebound_target_must_match(self):
        """计划重绑若指向同一目录的另一有效文件夹，提交前就要发现。"""
        rebind = app.file_tasks.rebind

        def changed(plan, fresh):
            """把复核文件夹的目标编号换成归档的编号。"""
            rebound = rebind(plan, fresh)
            return replace(rebound, action={**rebound.action, "to_id": 2})

        with patch.object(app.file_tasks, "rebind", side_effect=changed), self.assertRaisesRegex(DesktopError, "目标文件夹"):
            self.act(0)
        self.write.assert_not_called()
        self.assertFalse((self.root / "归档" / "蓝图.txt").exists())

    def test_unknown_result_never_reissued(self):
        """写入后的中断无法确定动作结果，即使再次观察也不能生成重发许可。"""
        self.write.side_effect = DesktopError("结果不明")
        with self.assertRaises(DesktopError):
            self.act(0)
        with self.assertRaisesRegex(DesktopError, "未核实"):
            self.port.observe()
        self.write.assert_called_once()
