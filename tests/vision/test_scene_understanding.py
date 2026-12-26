"""只读问答使用合成窗口数据。禁用桌面输入、真实采样和模型服务。"""

import base64
import threading
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

from PIL import Image, ImageDraw

from nowtime.adapters.models import compatible
from nowtime.adapters.windows import foreground as d, watch
from nowtime.application.conversation import awareness, turns
from nowtime.core.observation import WindowDetail


APP = watch.Source(22, "示例作品", 16, True)
RECT = (-2000, -20, -80, 1060)
TOOL = d.Control(50000, "按钮", "取色工具", (-840, 320, -800, 360), (1, 5), True, False)


def sample(*, source=APP, pixels=None, nodes=(), order=2):
    """通过与 Watch 相同的固定窗口采集入口，仅替换 Win32 与 UIA 读操作。"""
    if pixels is None:
        pixels = Image.new("RGB", (1920, 1080), "#363636")
        draw = ImageDraw.Draw(pixels)
        draw.rectangle((1840, 36, 1900, 100), "#00ff00")
        draw.rectangle((1160, 340, 1200, 380), "#ff0000")
    with (patch.object(d, "_target", return_value=(source.pid, source.title)),
          patch.object(d, "_rect", return_value=RECT),
          patch.object(d, "_scan", return_value=nodes),
          patch.object(d, "_client_pixels", return_value=pixels) as capture,
          patch.object(watch, "_monitor_pixels", side_effect=AssertionError("禁止整屏采样"))):
        frame = watch._sample(None, source, None, threading.Event(), order)
        assert capture.call_count == int(source.vision)
        return replace(frame, changed=True)


def content(frame, question, history=(), dialogue=(), mode="chat"):
    """读取用户消息内的附图和说明，不启动任何模型请求。"""
    parts = awareness.messages(frame, history, question, dialogue, [], mode, True)[1]["content"]
    note = "\n".join(p["text"] for p in parts if p["type"] == "text")
    pictures = [p["image_url"]["url"].split(",", 1)[-1] for p in parts if p["type"] == "image_url"]
    return note, pictures


def decode(jpeg):
    """还原附图以核对物理像素位置和对照顺序。"""
    with Image.open(BytesIO(base64.b64decode(jpeg)), formats=["JPEG"]) as image:
        return image.convert("RGB")


class ReadOnlyScene(unittest.TestCase):
    def test_one_capture_includes_original_resolution_crop_and_overview(self):
        """缩图与局部来自同次 PrintWindow，图像和原始像素不会进入文本、对象表示。"""
        frame = sample()
        with Image.open(BytesIO(frame.detail.jpeg)) as original:
            self.assertEqual(original.size, (1920, 1080))
        note, images = content(frame, "右上角那个图标是做什么的？")
        self.assertIn("当前帧局部", note)
        self.assertNotIn(frame.title, repr(frame))
        self.assertNotIn(frame.title, repr(frame.detail))
        self.assertNotIn(base64.b64encode(frame.detail.jpeg).decode("ascii"), str((note, images)))
        self.assertEqual(len(images), 2)
        self.assertEqual(images[-1], frame.image)
        self.assertEqual(decode(images[-1]).size, (1440, 810))
        crop = decode(images[0])
        self.assertEqual(crop.size, (704, 480))
        self.assertGreater(crop.getpixel((crop.width - 50, 60))[1], 230)

    def test_find_named_tool_again_after_reference_and_reject_ambiguity(self):
        """按当前同名对象重新定位，支持负屏幕坐标。两个可能的对象不得擅自消歧。"""
        recent = [{"role": "user", "content": "取色工具在哪里"},
                  {"role": "assistant", "content": "看右上角"}]
        frame = sample(nodes=(TOOL,))
        note, images = content(frame, "它的图标是怎样的？", dialogue=recent)
        self.assertIn("上轮提问", note)
        self.assertGreater(decode(images[0]).getpixel((352, 240))[0], 230)
        second = replace(TOOL, box=(-1870, 100, -1800, 150))
        frame = sample(nodes=(TOOL, second))
        note, images = content(frame, "取色工具在哪？")
        self.assertIn("歧义", note)
        self.assertEqual(images, [frame.image])
        _, images = content(frame, "右侧的取色工具是什么颜色？")
        self.assertEqual(len(images), 2)
        self.assertGreater(decode(images[0]).getpixel((352, 240))[0], 230)

    def test_temporal_difference_compares_real_matching_pixels(self):
        """检查局部变化包含前后真实像素，拒绝借用其它软件的历史画面。"""
        before = sample(order=1)
        after = sample(pixels=Image.new("RGB", (1920, 1080), "#363636"))
        # 同时有两个相隔很远的变化时回退到上一全图，不能任挑一个。
        _, pictures = content(after, "刚才发生了什么", [before])
        self.assertLessEqual(decode(pictures[0]).width, 640)
        pixels = Image.new("RGB", (1920, 1080), "#363636")
        ImageDraw.Draw(pixels).rectangle((1840, 36, 1900, 100), "#00ff00")
        after = sample(pixels=pixels)
        note, pictures = content(after, "什么东西不见了？", [before])
        self.assertEqual(len(pictures), 2)
        self.assertIn("左图", note)
        self.assertIn("局部像素差异", note)
        self.assertEqual(pictures[-1], after.image)
        pair = decode(pictures[0])
        self.assertEqual(pair.size, (1032, 480))
        self.assertGreater(pair.getpixel((256, 240))[0], 230)
        self.assertLess(pair.getpixel((776, 240))[0], 90)
        wrong_owner = replace(before, snapshot=replace(before.snapshot, pid=999))
        note, pictures = content(after, "刚刚那条红线为什么消失了？", [wrong_owner])
        self.assertIn("没有可比较", note)
        self.assertEqual(pictures, [after.image])

    def test_local_icon_change_survives_the_history_filter(self):
        """16 像素的自绘可见性图标不会被全局降采样淹没，单像素闪烁光标不入历史。"""
        pixels = Image.new("RGB", (1920, 1080), "#363636")
        old = sample(pixels=pixels.copy(), order=1)
        cursor = pixels.copy()
        ImageDraw.Draw(cursor).line((128, 128, 128, 148), "white")
        self.assertFalse(watch._local_change(old, sample(pixels=cursor)))
        ImageDraw.Draw(pixels).rectangle((128, 128, 143, 143), "white")
        after = sample(pixels=pixels)
        self.assertFalse(watch._different(watch._thumbnail(old), watch._thumbnail(after)))
        self.assertTrue(watch._local_change(old, after))
        with patch.object(watch, "_thumbnail", side_effect=AssertionError("静止帧无需补算")):
            self.assertFalse(watch._local_change(old, old))

    def test_detail_cannot_be_reused_or_sent_to_action_and_alert(self):
        """替换前一帧、动作及提醒保留原图协议，同源清晰图不得跨帧混用。"""
        before = sample(order=1)
        after = sample(pixels=Image.new("RGB", (1920, 1080), "black"))
        stale = replace(after, detail=before.detail)
        _, pictures = content(stale, "右上角工具")
        self.assertEqual(pictures, [after.image])
        _, pictures = content(before, "点击右上角", mode="act")
        self.assertEqual(pictures, [before.image])
        _, pictures = content(after, "右上角的变化", history=[before], mode="alert")
        self.assertEqual(len(pictures), 2)
        self.assertLessEqual(decode(pictures[0]).width, 640)
        empty = replace(after, detail=WindowDetail(after.snapshot, b""))
        note, pictures = content(empty, "右上角有什么？")
        self.assertIn("仅有全局缩图", note)
        self.assertEqual(pictures, [after.image])

    def test_sensitive_field_between_scan_and_pixels_invalidates_both(self):
        """首检和拍照后检查之间出现密码框时不交付任何细节。"""
        with (patch.object(d, "_target", return_value=(APP.pid, APP.title)),
              patch.object(d, "_rect", return_value=RECT),
              patch.object(d, "_scan", side_effect=[(), d.DesktopError("敏感字段")]),
              patch.object(d, "_client_pixels", return_value=Image.new("RGB", (1920, 1080))) as read,
              patch.object(d, "_jpeg") as jpeg, self.assertRaisesRegex(d.DesktopError, "敏感")):
            watch._sample(None, APP, None, threading.Event(), 1)
        read.assert_called_once()
        jpeg.assert_not_called()

    def test_text_permission_no_capture_and_read_only_never_dispatches(self):
        """文字共享不读图，问答即使收到动作字符串也只能返回文本。"""
        text = sample(source=replace(APP, vision=False))
        self.assertIsNone(text.detail)
        self.assertIsNone(text.image)
        frame = sample()
        events = []
        with (patch.object(compatible, "stream", return_value=iter(['{"type":"click","id":1}'])) as stream,
              patch.object(d, "execute", side_effect=AssertionError("只读禁止动作")),
              patch.object(d, "_client_pixels", side_effect=AssertionError("禁止补拍"))):
            turns.live(compatible.PRESETS[0], frame, (), "看看右上角", [], [], "chat", threading.Event(),
                       lambda kind, value: events.append(kind))
        self.assertEqual(events[-1], "finish")
        self.assertNotIn("proposal", events)
        self.assertEqual(sum(p["type"] == "image_url" for p in stream.call_args.args[1][1]["content"]), 2)
