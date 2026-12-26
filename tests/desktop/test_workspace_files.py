"""不启动软件的工作副本回归。只读写项目 build 下的独立合成文件。"""

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from nowtime.adapters.windows import workspace_files as files
from nowtime.core.observation import DesktopError
from nowtime.paths import ROOT


class CopyTests(TestCase):
    """从原件选择、独立修改到另存，逐步核对磁盘和文件身份。"""

    def setUp(self):
        """每例单独隔离路径，强制默认数据目录也指向本次样本。"""
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=ROOT / "build")))
        self.enterContext(patch.object(files, "PATHS", replace(files.PATHS, data=self.folder / "setting")))
        self.source = self.folder / "雪 夜.层级.ora"
        self.source.write_bytes(b"original")
        self.result = self.folder / "成果.ora"

    def _changed(self):
        """模拟专业应用通过同目录替换保存文档。"""
        copy = files.prepare(self.source)
        updated = copy.path.with_suffix(".temp")
        updated.write_bytes(b"new")
        updated.replace(copy.path)
        return copy, files.inspect(copy)

    def test_independent_and_verified(self):
        """相同原件可建立不同任务，改变副本不能修改原件或其他任务。"""
        other = files.prepare(self.source)
        self.assertFalse(files.inspect(other).changed)
        copy, revision = self._changed()
        self.assertNotEqual(copy.task_id, other.task_id)
        self.assertTrue(revision.changed)
        self.assertEqual(revision.size, 3)
        with self.assertRaises(DesktopError):
            files.deliver(other, revision, self.result)
        self.assertEqual(files.deliver(copy, revision, self.result), self.result)
        self.assertEqual(self.result.read_bytes(), b"new")
        self.assertEqual(copy.path.read_bytes(), b"new")
        self.assertEqual(other.path.read_bytes(), b"original")
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_recover_after_restart(self):
        """另一进程只能凭用户重选的双方核实同一任务，重新检查后另存。"""
        copy, _ = self._changed()
        records = files.PATHS.data / "workspace-receipts"
        self.assertEqual({p.name for p in records.iterdir()}, {".key", copy.task_id})
        for item in records.iterdir():
            self.assertEqual(item.stat().st_size, 32)
            self.assertNotIn(self.source.name.encode(), item.read_bytes())
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "tests.desktop.test_workspace_files", "--recover",
             str(copy.path.relative_to(self.folder))], cwd=ROOT,
            env=dict(os.environ, TEMP=str(self.folder), TMP=str(self.folder)),
            capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.result.read_bytes(), b"new")
        self.assertEqual(copy.path.read_bytes(), b"new")
        self.assertEqual(self.source.read_bytes(), b"original")
        restored = files.recover(self.source, copy.path)
        with self.assertRaises(DesktopError):
            files.deliver(restored, files.inspect(restored), self.result)
        self.assertEqual(self.result.read_bytes(), b"new")

    def test_recover_only_selected(self):
        """同名不同来源、来源被改写、目录迁移和工作进程均不得恢复。"""
        copy, _ = self._changed()
        other = self.folder / "other" / self.source.name
        other.parent.mkdir()
        other.write_bytes(self.source.read_bytes())
        raw = files._open
        with patch.object(files, "_open", wraps=raw) as opened:
            with self.assertRaises(DesktopError):
                files.recover(other, copy.path)
            self.assertNotIn(self.source, [call.args[1] for call in opened.call_args_list])
        with self.assertRaises(DesktopError):
            files.recover(self.source, other)
        with patch.object(files, "PATHS", replace(files.PATHS, work_session=8)), self.assertRaises(DesktopError):
            files.recover(self.source, copy.path)
        with copy.path.open("ab"), self.assertRaises(DesktopError):
            files.recover(self.source, copy.path)
        copy.path.parent.rename(copy.path.parent.with_name("archived"))
        copy.path.parent.mkdir()
        copy.path.write_bytes(b"new")
        with self.assertRaises(DesktopError):
            files.recover(self.source, copy.path)
        copy, _ = self._changed()
        self.source.write_bytes(b"changed")
        with self.assertRaisesRegex(DesktopError, "原件"):
            files.recover(self.source, copy.path)
        self.assertFalse(self.result.exists())

    def test_recover_record(self):
        """损坏、缺失、跨任务调换或丢失本地密钥时不能通过重选重新建立基线。"""
        copy, _ = self._changed()
        other = files.prepare(self.source)
        records = files.PATHS.data / "workspace-receipts"
        path = records / copy.task_id
        initial = path.read_bytes()
        for data in (b"x", b"x"*32, (records / other.task_id).read_bytes()):
            path.write_bytes(data)
            with self.assertRaises(DesktopError):
                files.recover(self.source, copy.path)
        path.rename(records / "missing")
        with self.assertRaises(DesktopError):
            files.recover(self.source, copy.path)
        self.assertFalse(path.exists())
        path.write_bytes(initial)
        self.assertEqual(files.recover(self.source, copy.path), copy)
        (records / ".key").rename(records / "missing-key")
        with self.assertRaises(DesktopError):
            files.recover(self.source, copy.path)
        self.assertFalse((records / ".key").exists())

    def test_source_changed_or_replaced(self):
        """同名替换与原地修改都不能冒充初始原件，保留冲突双方。"""
        for swap in (True, False):
            with self.subTest(swap=swap):
                copy, revision = self._changed()
                original = self.source.stat()
                if swap:
                    other = self.folder / "other.ora"
                    other.write_bytes(self.source.read_bytes())
                    other.replace(self.source)
                else:
                    self.source.write_bytes(b"mutating")
                os.utime(self.source, ns=(original.st_atime_ns, original.st_mtime_ns))
                with self.assertRaisesRegex(DesktopError, "原件"):
                    files.inspect(copy)
                with self.assertRaises(DesktopError):
                    files.deliver(copy, revision, self.result)
                self.assertFalse(self.result.exists())
                self.assertEqual(copy.path.read_bytes(), b"new")

    def test_work_changed_after_review(self):
        """另存位置选择期间工作副本继续变化时，旧修订失效。"""
        copy, revision = self._changed()
        copy.path.write_bytes(b"two")
        with self.assertRaisesRegex(DesktopError, "确认后"):
            files.deliver(copy, revision, self.result)
        self.assertFalse(self.result.exists())
        self.assertFalse(list(self.folder.glob("*.part")))
        self.assertEqual(files.deliver(copy, files.inspect(copy), self.result).read_bytes(), b"two")

    def test_directory_rebound(self):
        """任务文件夹移走，即使在原位置重建同名文件也不重新授权。"""
        copy, revision = self._changed()
        copy.path.parent.rename(copy.path.parent.with_name("old"))
        copy.path.parent.mkdir()
        copy.path.write_bytes(b"new")
        with self.assertRaisesRegex(DesktopError, "目录已被替换"):
            files.inspect(copy)
        with self.assertRaises(DesktopError):
            files.deliver(copy, revision, self.result)

    def test_busy_handles(self):
        """其他进程可能仍在编辑。独占检查失败时禁止读到活跃文档。"""
        with self.source.open("ab"), self.assertRaises(DesktopError):
            files.prepare(self.source)
        copy, revision = self._changed()
        with copy.path.open("ab"), self.assertRaises(DesktopError):
            files.deliver(copy, revision, self.result)
        self.assertFalse(self.result.exists())

    def test_no_overwrite_even_if_racing(self):
        """最终原子发布前出现同名文件，不能覆盖或删除第三方文件。"""
        copy, revision = self._changed()
        rename = files.fs.SetFileInformationByHandle

        def contest(handle, code, value):
            """在最后一步前模拟另一个应用写入同名成果。"""
            if code == files.fs.FileRenameInfo:
                self.result.write_bytes(b"other")
            return rename(handle, code, value)

        with patch.object(files.fs, "SetFileInformationByHandle", side_effect=contest), self.assertRaises(DesktopError):
            files.deliver(copy, revision, self.result)
        self.assertEqual(self.result.read_bytes(), b"other")
        self.assertFalse(list(self.folder.glob("*.part")))
        for path in (self.source, self.result, copy.path.parent / "文件.ora", self.result.with_suffix(".cmd"),
                     self.result.with_suffix(".jpg")):
            with self.subTest(path=path.name), self.assertRaises(DesktopError):
                files.deliver(copy, revision, path)
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_path_and_device_guard(self):
        """拒绝远程、设备和空文件名，先验证字面路径再接触磁盘。"""
        with patch.object(files.fs, "CreateFile") as opened, patch.object(files.fs, "GetDriveType") as drive:
            for invalid in (r"\\server\thing.ora", r"\\?\X:\local.ora", r"\\.\pipe\file.ora",
                            r"X:\a\..\b.ora", r"X:\con.txt", "X:\\tmp\\word.ora:body", "X:\\a.ora ",
                            r"relative.ora", "X:tmp.ora", "X:\\a\u202etxt.ora"):
                with self.subTest(invalid=invalid), self.assertRaises(DesktopError):
                    files.prepare(invalid)
            drive.assert_not_called()
            drive.return_value = files.fs.DRIVE_REMOTE
            with self.assertRaises(DesktopError):
                files.prepare(self.source)
            opened.assert_not_called()

    def test_deny_unsafe_files(self):
        """额外数据流、可执行内容、脚本和硬链接不得伪装成普通作品。"""
        link = self.folder / "hard.ora"
        link.hardlink_to(self.source)
        for name, data in (("a.EXE", b"a"), ("masked.ora", b"MZabc"), ("opaque.ora", b"#!shell"),
                           ("a.lnk", b"x"), ("unknown", b"plain")):
            file = self.folder / name
            file.write_bytes(data)
            with self.subTest(name=name), self.assertRaises(DesktopError):
                files.prepare(file)
        with self.assertRaises(DesktopError):
            files.prepare(link)
        flagged = self.folder / "flag.ora"
        flagged.write_bytes(b"safe")
        Path(str(flagged)+":Zone.Identifier").write_bytes(b"fixture")
        with self.assertRaisesRegex(DesktopError, "数据流"):
            files.prepare(flagged)

    def test_reparse_and_worker(self):
        """替身只改变实际父目录的属性，验证重解析检查覆盖所有上级目录。"""
        raw = files.fs.GetFileInformationByHandle

        def marked(handle):
            """模拟祖先目录被替换为联接点。"""
            info = raw(handle)
            path = Path(files.fs.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\"))
            if path == self.folder:
                return (info[0] | files.con.FILE_ATTRIBUTE_REPARSE_POINT, *info[1:])
            return info

        with patch.object(files.fs, "GetFileInformationByHandle", side_effect=marked), self.assertRaises(DesktopError):
            files.prepare(self.source)
        with patch.object(files, "PATHS", replace(files.PATHS, work_session=8)), self.assertRaises(DesktopError):
            files.prepare(self.source)

    def test_cancel_during_write(self):
        """复制过程中取消时半成品不可见，不触碰现有副本。"""
        copy, revision = self._changed()
        stop = Event()
        write = files.fs.WriteFile

        def abort(*args):
            """仅取消文件操作。"""
            result = write(*args)
            stop.set()
            return result

        with patch.object(files, "_BYTES", 1), patch.object(files.fs, "WriteFile", side_effect=abort):
            with self.assertRaisesRegex(DesktopError, "取消"):
                files.deliver(copy, revision, self.result, stop=stop)
        self.assertFalse(self.result.exists())
        self.assertFalse(list(self.folder.glob("*.part")))
        self.assertEqual(copy.path.read_bytes(), b"new")

    def test_unchanged_and_short_write(self):
        """未变更不予交付，错误写入没有完成凭据。"""
        copy = files.prepare(self.source)
        with self.assertRaisesRegex(DesktopError, "尚未改变"):
            files.deliver(copy, files.inspect(copy), self.result)
        copy.path.write_bytes(b"please review")
        revision = files.inspect(copy)
        with patch.object(files.fs, "WriteFile", return_value=(0, 1)), self.assertRaises(DesktopError):
            files.deliver(copy, revision, self.result)
        with patch.object(files.fs, "WriteFile", return_value=(0, revision.size)), self.assertRaises(DesktopError):
            files.deliver(copy, revision, self.result)
        self.assertFalse(self.result.exists())
        self.assertFalse(list(self.folder.glob("*.part")))

    def test_offscreen(self):
        """隔离 Qt 平台、语音和工作目录，不打开真实文件对话框。"""
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "tests.desktop.test_workspace_files", "--offscreen"],
            cwd=ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", TEMP=str(self.folder), TMP=str(self.folder)),
            capture_output=True, text=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS offscreen", result.stdout)


def _offscreen():
    """实际加载页签，文件选择与成果另存都固定在独立样本目录。"""
    from PySide6.QtWidgets import QApplication, QFileDialog
    from nowtime.ui.workspace_files import Copies

    app = QApplication([])
    assert app.platformName() == "offscreen"
    folder = Path(os.environ["TEMP"])
    assert folder.parent == ROOT / "build"
    original = folder / "雾夜.ora"
    original.write_bytes(b"abc")
    target = folder / "new.ora"

    def wait(page):
        """主循环仅等待独立线程结束并消费结果。"""
        end = monotonic()+4
        while page._future is not None:
            app.processEvents()
            sleep(.01)
            assert monotonic() < end
        app.processEvents()

    with (patch.object(files, "PATHS", replace(files.PATHS, data=folder / "本地数据")),
          patch.object(QFileDialog, "getOpenFileName", return_value=(str(original), "")) as choose,
          patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")) as save):
        page = Copies()
        page.resize(428, 400)
        page.show()
        assert not page.review.isEnabled() and not page.export.isEnabled()
        page.choose.click()
        wait(page)
        assert page.width() == 428 and page.items.count() == 1
        assert page.review.isEnabled() and not page.export.isEnabled()
        copy = Path(page.location.text())
        assert copy.is_relative_to(folder) and page.location.isReadOnly()
        copy.write_bytes(b"updated")
        page.shutdown()
        page.close()
        page = Copies()
        page.show()
        assert not page.items.count()
        choose.side_effect = [(str(copy), ""), ("", ""), (str(copy), ""), (str(original), "")]
        page.restore.click()
        assert page._future is None and not page.items.count()
        page.restore.click()
        wait(page)
        choose.side_effect = None
        assert page.items.count() == 1 and Path(page.location.text()) == copy and not page.export.isEnabled()
        page.review.click()
        wait(page)
        assert page.export.isEnabled()
        original.write_bytes(b"conflict")
        page.export.click()
        wait(page)
        assert not target.exists() and "原件" in page.status.text() and not page.export.isEnabled()
        page.choose.click()
        wait(page)
        Path(page.location.text()).write_bytes(b"final")
        page.review.click()
        wait(page)
        page.items.setCurrentIndex(0)
        assert not page.export.isEnabled()
        page.items.setCurrentIndex(1)
        page.review.click()
        wait(page)
        page.export.click()
        wait(page)
        assert target.read_bytes() == b"final" and original.read_bytes() == b"conflict"
        for call in choose.call_args_list + save.call_args_list:
            assert call.kwargs["options"] & QFileDialog.DontUseNativeDialog
            assert call.kwargs["options"] & QFileDialog.DontResolveSymlinks
        with patch("nowtime.ui.workspace_files.Thread.start", side_effect=RuntimeError):
            page.review.click()
        assert page.review.isEnabled() and not page.export.isEnabled()

        def delayed(copy, *, stop):
            """让关闭发生在工作线程尚未返回的时刻。"""
            assert stop.wait(3)
            raise DesktopError("已停止")

        with patch.object(files, "inspect", side_effect=delayed):
            page.review.click()
            page.cancel.click()
            wait(page)
            assert page.review.isEnabled() and "已停止" in page.status.text()
            page.review.click()
            future = page._future
            page.shutdown()
            assert isinstance(future.exception(timeout=4), DesktopError)
        assert not page.choose.isEnabled()
        page.close()
    print("PASS offscreen")


if __name__ == "__main__" and sys.argv[1:] == ["--offscreen"]:
    _offscreen()
elif __name__ == "__main__" and sys.argv[1:2] == ["--recover"]:
    folder = Path(os.environ["TEMP"])
    assert folder.parent == ROOT / "build"
    with patch.object(files, "PATHS", replace(files.PATHS, data=folder / "setting")):
        recovered = files.recover(folder / "雪 夜.层级.ora", folder / sys.argv[2])
        files.deliver(recovered, files.inspect(recovered), folder / "成果.ora")
