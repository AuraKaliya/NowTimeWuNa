"""维护边界测试使用小型临时对象，不访问用户实际安装。"""

import io
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.release import installer as tool


class InstallTests(unittest.TestCase):
    """验证路径、文件身份、外置资源归属和中断续传。"""

    def setUp(self):
        """为每个场景建立独立目录与合成对象。"""
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = dict(id=uuid.uuid4().hex, format=1, root=str(self.base / "program"),
                          data=str(self.base / "data"), models=str(self.base / "models"),
                          libraries=str(self.base / "libs"), owned=[])
        self.item = self.base / "fixture"
        self.item.write_bytes(b"ABC")
        self.row = dict(sha256=tool.sha(self.item), size=3)
        self.subject = tool.Install(SimpleNamespace(), {}, self.state)

    def test_names(self):
        """拒绝相对越界、设备名与文件流。"""
        for name in ("../outside", "/a", "C:/a", "con", "a/NUL.bin", "a:b", "a//b", "a/.", "a."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                tool.child(self.base, name)

    def test_not_owned(self):
        """来源相同的外置模型只读复用，卸载时不删除。"""
        model = Path(self.state["models"]) / "fixture"
        model.parent.mkdir()
        model.write_bytes(self.item.read_bytes())
        existing = self.subject.existing("voice", dict(files={"fixture": self.row}, digest="a"))
        self.assertTrue(existing["external"])
        self.assertEqual(tool.remove_owned(self.state), 0)
        self.assertTrue(model.is_file())

    def test_changed_and_unknown_preserved(self):
        """仅删除登记且字节不变的对象，留存后来新增或修改的文件。"""
        record = self.subject.reserve("main", dict(same=self.row, changed=self.row))
        folder = Path(record["path"])
        for key in ("same", "changed", "unknown"):
            (folder / key).write_bytes(b"ABC")
        self.assertTrue(tool.verify_files(folder, {"same": self.row}))
        (folder / "changed").write_bytes(b"new")
        self.assertFalse(tool.verify_files(folder, {"changed": self.row}))
        self.assertEqual(tool.remove_owned(self.state), 1)
        self.assertFalse((folder / "same").exists())
        self.assertEqual((folder / "changed").read_bytes(), b"new")
        self.assertTrue((folder / "unknown").is_file())

    def test_forged_path(self):
        """修改归属记录不能让卸载指向另一个位置。"""
        record = self.subject.reserve("main", dict(fixture=self.row))
        record["path"] = str(self.base)
        with self.assertRaises(ValueError):
            tool.remove_owned(self.state)
        self.assertTrue(self.item.is_file())

    def test_resume(self):
        """模拟服务器接受或忽略区间请求，最后仍须核实整个文件。"""
        for status, body in ((200, b"ABC"), (206, b"BC")):
            target = self.base / str(status)
            target.with_suffix(".part").write_bytes(b"A")
            reply = io.BytesIO(body)
            reply.status = status
            reply.url = "https://example.invalid/file"
            reply.headers = {"Content-Range": "bytes 1-2/3"}
            with patch.object(tool.urllib.request, "urlopen", return_value=reply) as send:
                tool.download("https://example.invalid", "file", target, self.row)
                self.assertEqual(send.call_args.args[0].headers["Range"], "bytes=1-")
            self.assertTrue(tool.matches(target, self.row))

    def test_bad_source(self):
        """未校验完成的中间件不会激活。"""
        target = self.base / "download"
        reply = io.BytesIO(b"BAD")
        reply.status = 200
        reply.url = "https://example.invalid/file"
        with patch.object(tool.urllib.request, "urlopen", return_value=reply), self.assertRaises(ValueError):
            tool.download("https://example.invalid", "file", target, self.row)
        self.assertFalse(target.exists())

    def test_previous_survives_failure(self):
        """激活指针写入失败时保留旧配置。"""
        pointer = self.base / "active.json"
        tool.atomic(pointer, {"current": 1})
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            tool.atomic(pointer, {"current": 2})
        self.assertEqual(json.loads(pointer.read_bytes()), {"current": 1})
