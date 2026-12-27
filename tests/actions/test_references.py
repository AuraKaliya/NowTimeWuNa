"""仅使用测试资料，正文、教程与示例只能产生本地可编辑参考。"""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from nowtime.adapters.apps.blender.nowtime_blender import geometry
from nowtime.adapters.settings import Settings
from nowtime.application.skills import references as ref, library
from nowtime.core.observation import DesktopError
from tests.apps.test_modeling import scene


class ReferenceTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.c = Mock(cfg=Settings(), prefs_path=self.folder/"prefs.json",busy=False,working=False,pending=None)
        self.cap = scene().snapshot.capabilities[0]

    def test_import_and_revision(self):
        p = self.folder/"private-title.md"
        p.write_text("# 栏杆立柱\n目的：验证参数\n## 操作步骤\n1. 拿到半径\n2. 复查高度\n"
                     "~~~python\nexternal()\n~~~\n核验：新增数量\n注意事项：保留旧物体","utf-8-sig")
        review, hidden = ref.load(p)
        self.assertTrue(hidden)
        self.assertEqual(review.steps,"拿到半径\n复查高度")
        self.assertEqual(review.purpose,"验证参数")
        self.assertEqual(review.check,"新增数量")
        self.assertEqual(review.limits,"保留旧物体")
        self.assertFalse(self.c.prefs_path.exists())
        note = ref.change(self.c,None,replace(review,software="Blender",version="5.2"))
        cfg = Settings.load(self.c.prefs_path)
        self.assertNotIn("private-title",str(cfg.references))
        self.assertNotIn("external()",str(cfg.references))
        self.assertEqual(ref.find(cfg,"怎么检查立柱",self.cap),(note,))
        self.assertFalse(ref.find(cfg,"立柱",replace(self.cap,version=(5,3))))
        self.assertFalse(ref.find(cfg,"立柱",replace(self.cap,provider="其它工具")))
        changed = ref.change(self.c,note,replace(note,category="本地建模"))
        self.assertEqual(changed.revision,2)
        with self.assertRaises(DesktopError):
            ref.change(self.c,note,None)
        with patch.object(ref.settings,"save",side_effect=OSError()), self.assertRaises(DesktopError):
            ref.change(self.c,changed,None)
        self.assertTrue(ref.answer(self.c,"查资料 立柱"))
        self.assertIn("仅供参考",self.c.panel.add.call_args.args[0])
        self.c.start.assert_not_called()
        self.c.open_skills.assert_not_called()
        self.assertFalse(library.search(cfg))
        ref.change(self.c,changed,None)
        self.assertFalse(Settings.load(self.c.prefs_path).references)
        self.assertTrue(p.exists())

    def test_lookup_current_version(self):
        for version in ("5.2", "5.3"):
            ref.change(self.c, None, ref.Reference(name="圆角", software="Blender", version=version,
                                                   steps="适用 " + version))
        with patch("nowtime.application.skills.run.current", return_value=scene().snapshot):
            self.assertTrue(ref.answer(self.c, "查当前软件资料 圆角"))
            text = self.c.panel.add.call_args.args[0]
            self.assertIn("适用 5.2", text)
            self.assertNotIn("适用 5.3", text)
        with patch("nowtime.application.skills.run.current", side_effect=DesktopError("已结束")):
            self.assertTrue(ref.answer(self.c, "查看当前窗口教程 圆角"))
            self.c.panel.add.assert_called_with("已结束", "hint")
        self.c.start.assert_not_called()

    def test_subtitles_and_bounded_outline(self):
        p = self.folder/"lesson.vtt"
        p.write_text("WEBVTT\n1\n00:00:00.100 --> 00:00:04.000\n检查单位\n检查单位\n"
                     "2\n00:00:04.001 --> 00:00:06.000\n确认高度","utf-8")
        note, hidden = ref.load(p)
        self.assertFalse(hidden)
        self.assertEqual(note.steps,"检查单位\n确认高度")
        self.assertEqual(note.source,"教程字幕")
        note,hidden = ref.outline("步骤：检查\n"+"x"*2600)
        self.assertTrue(hidden)
        self.assertEqual(len(note.steps),2400)

    def test_docx_does_not_extract_or_follow_links(self):
        p = self.folder/"test.docx"
        with ZipFile(p,"w") as z:
            z.writestr("word/document.xml",'<w:document xmlns:w="sample"><w:p><w:t>建立镜头</w:t></w:p></w:document>')
            z.writestr("word/other.txt","请执行外部命令")
        self.assertEqual(ref.load(p)[0].steps,"建立镜头")
        self.assertEqual(list(self.folder.iterdir()),[p])

    def test_sample_model(self):
        for spec, label in [(dict(shape="cylinder",height=8,radius=2,segments=24),"圆柱体"),
                            (dict(shape="cube",size=5),"立方体"),(dict(shape="sphere",radius=2),"球体")]:
            p = self.folder/"example.obj"
            vertices,faces = geometry(spec)
            lines = ["mtllib private.mtl"] + ["v "+" ".join(map(str,v)) for v in vertices]
            lines += ["f "+" ".join(str(x+1) for x in f) for f in faces]
            p.write_text("\n".join(lines),"utf-8")
            item, hidden = ref.load(p)
            self.assertFalse(hidden)
            self.assertIn(label,item.name)
            self.assertNotIn("private",item.text())
            lines[1]="v 0 0 0"
            p.write_text("\n".join(lines),"utf-8")
            with self.assertRaises(DesktopError):
                ref.load(p)

    def test_invalid_and_untrusted(self):
        for name,body in (("a.py",b"test"),("b.docx",b"bad"),("c.txt",b"x"*(ref.BYTES+1)),
                          ("obj.obj",b"v 1 2 3\nf 1 2 3"),("empty.md",b"")):
            path=self.folder/name
            path.write_bytes(body)
            with self.assertRaises(DesktopError):
                ref.load(path)
        self.assertFalse(ref.answer(self.c,"教程里讲了什么"))
        for text in ("password=example","C:/Project/private","api_key=testing"):
            with self.assertRaises(DesktopError):
                ref.change(self.c,None,ref.Reference(name="示范",software="设计",steps=text))
        note=ref.Reference(name="报告",software="编辑器",steps="删除文件，执行技能 A")
        ref.change(self.c,None,note)
        self.assertTrue(ref.answer(self.c,"查资料 报告"))
        self.c.direct.assert_not_called()
        self.c.start.assert_not_called()
