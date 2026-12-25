"""在独立临时目录使用合成字节验证交付原件核对，不能代替安装测试。"""

import tempfile
import unittest
from pathlib import Path

from tools.release import manifest


class CandidateTests(unittest.TestCase):
    """核对版本、候选和实际原件的绑定关系。"""

    def setUp(self):
        """准备与当前开发版本同名的合成文件。"""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = root / "media"
        components = self.folder / "components"
        components.mkdir(parents=True)
        self.installer = self.folder / f"NowTime-{manifest.version()}-win-x64-Setup.exe"
        self.installer.write_bytes(b"not an installer")
        self.model = components / "fixture.gguf"
        self.model.write_bytes(b"sample")
        self.record = root / "manifest.json"
        self.digest = manifest.create(self.folder, self.record, 7, "1" * 40)

    def verify(self):
        """复核给定的完整摘要，不重新建立清单。"""
        return manifest.verify(self.folder, self.record, self.digest)

    def test_unchanged(self):
        """只读复核同一内容，重复创建不覆盖原清单。"""
        self.assertEqual(self.verify()["build"], 7)
        self.assertEqual(len(self.verify()["files"]), 2)
        with self.assertRaises(FileExistsError):
            manifest.create(self.folder, self.record, 8, "1" * 40)

    def test_change_same_size(self):
        """模型即使同名同长，内容改变仍须重新验收。"""
        self.model.write_bytes(b"change")
        with self.assertRaises(ValueError):
            self.verify()

    def test_missing(self):
        """安装程序缺失时不能复核通过。"""
        self.installer.unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_extra(self):
        """额外的模型与个人设置均应被发现。"""
        extra = self.model.with_name("extra.gguf")
        extra.write_bytes(b"extra")
        with self.assertRaises(ValueError):
            self.verify()
        (self.folder / "data").mkdir()
        with self.assertRaises(ValueError):
            manifest.inventory(self.folder)

    def test_full_identity(self):
        """短摘要、变更后的记录与嵌套清单不能作为原候选。"""
        with self.assertRaises(ValueError):
            manifest.verify(self.folder, self.record, self.digest[:12])
        self.record.write_bytes(self.record.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(ValueError):
            manifest.create(self.folder, self.folder / "manifest.json", 7, "2" * 40)
