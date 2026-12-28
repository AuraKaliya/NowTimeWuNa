"""仅使用合成控件和本机内存图，覆盖控件文字、截图、细节和整屏隐私。"""

import base64
from dataclasses import replace
from io import BytesIO
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from nowtime.adapters.windows import foreground as d, monitors, watch, window_tree
from nowtime.core.observation import DesktopError, FrameMoved

RECT = (-900, 120, 900, 420)
FIELD = (-450, 170, -150, 230)
SOURCE = watch.Source(30, "公开资料", 21)
CREDENTIAL = "sk-" + "Q" * 27


def control(name, box=FIELD, role=50020, *, password=False, value=None, key=31):
    """模拟 UIA 缓存，保持坐标为绝对物理像素。"""
    rect = Mock(left=box[0], top=box[1], right=box[2], bottom=box[3])
    obj = Mock(CachedNativeWindowHandle=0, CachedProcessId=21, CachedIsPassword=password,
               CachedName=name, CachedBoundingRectangle=rect, CachedControlType=role,
               CachedLocalizedControlType="元素", CachedIsEnabled=True)
    obj.GetCachedPropertyValue.return_value = (key,)
    obj.GetCachedPropertyValueEx.side_effect = lambda prop, _: value if prop == 987 else None
    return obj


def tree(*nodes):
    """每一次调用可以返回不同的可见树。"""
    sample = Mock(Length=len(nodes))
    sample.GetElement.side_effect = nodes.__getitem__
    return sample


class Redaction(TestCase):
    def setUp(self):
        self.api, ui = Mock(), Mock(UIA_ValueValuePropertyId=987)
        self.root = self.api.ElementFromHandle.return_value
        self.root.CurrentNativeWindowHandle = 0
        self.root.CurrentIsPassword = False
        self.root.CurrentName = "公开资料"
        self.find = self.root.FindAllBuildCache
        self.enterContext(patch.object(d, "_UI", ui))
        self.enterContext(patch.object(d.win32process, "GetWindowThreadProcessId", return_value=(1, 21)))
        self.enterContext(patch.object(d, "_target", return_value=(21, "公开资料")))
        self.enterContext(patch.object(d, "_rect", return_value=RECT))
        self.raw = Image.new("RGB", (1800, 300), "white")
        self.raw.paste("red", (450, 50, 750, 110))
        self.grab = self.enterContext(patch.object(d, "_client_pixels", side_effect=lambda *_: self.raw.copy()))
        self.other = control("笔刷预览", (0, 280, 250, 340), 50000, key=46)

    def observe(self):
        return watch._sample(self.api, SOURCE, None, Event(), 1)

    def test_public_headings_and_browser_caption(self):
        for label in ("Secret scanning", "Secret scanning alerts", "Password reset guide",
                      "Token usage", "密钥管理与安全说明", "如何修改密码", "验证码帮助", "API key documentation"):
            with self.subTest(label=label):
                self.root.CurrentName = label
                self.find.return_value = tree(control(label))
                frame = self.observe()
                self.assertIn(label, frame.text)
                self.assertTrue(frame.image)
                self.assertEqual(frame.snapshot.coverage, "可见范围")
                with patch.object(window_tree.gui, "GetWindowText", return_value=label):
                    self.assertEqual(window_tree._caption(SOURCE.hwnd), label)

    def test_password_and_credentials_mask_before_any_resize(self):
        for item in (control("看似普通", role=50004, password=True), control("验证码", role=50004),
                     control("API Key: example-only"), control("密钥＝非常短的值"), control(CREDENTIAL),
                     control("Bearer " + "A"*24), control("标识", role=50004, value=CREDENTIAL)):
            with self.subTest(role=item.CachedControlType):
                self.find.return_value = tree(item, control("相交控件", (-400, 181, -360, 222)), self.other)
                frame = self.observe()
                self.assertEqual([c.name for c in frame.snapshot.controls], ["笔刷预览"])
                self.assertNotIn(CREDENTIAL, frame.text + repr(frame) + repr(frame.snapshot))
                self.assertEqual(frame.snapshot.coverage, "部分")
                for encoded in (base64.b64decode(frame.image), frame.detail.jpeg):
                    with Image.open(BytesIO(encoded)) as image:
                        scale = image.width / 1800
                        for x, y in [(455, 55), (600, 70), (744, 105)]:
                            self.assertLess(max(image.getpixel((round(x*scale), round(y*scale)))), 100)
                        self.assertGreater(min(image.getpixel((round(1070*scale), round(190*scale)))), 225)
                with self.assertRaises(DesktopError):
                    d.describe(frame.snapshot, dict(type="click", x=333, y=265))
                self.assertIn("笔刷预览", d.describe(frame.snapshot, dict(type="click", id=1)))

    def test_text_only_drops_secrets_and_related_nodes_without_capture(self):
        self.find.return_value = tree(control("Secret scanning"), control(CREDENTIAL, (50, 150, 250, 210)),
                                     control("包含私密值的父控件", (44, 150, 255, 211)))
        snap = d._observe(self.api, SOURCE.hwnd, False)
        self.assertNotIn(CREDENTIAL, snap.text)
        self.assertNotIn("父控件", snap.text)
        self.assertIn("Secret scanning", snap.text)
        self.grab.assert_not_called()

    def test_unmapped_or_changing_never_encodes(self):
        for box in ((0,0,0,0), (1000,210,1120,330), (0,0,8,8), (22,320,10,330)):
            self.find.return_value = tree(control("隐藏", box, password=True), self.other)
            with self.assertRaises(FrameMoved):
                self.observe()
        self.grab.assert_not_called()
        self.find.side_effect = [tree(self.other), tree(self.other, control(CREDENTIAL))]
        with patch.object(d, "_jpeg") as encode, self.assertRaises(FrameMoved):
            self.observe()
        encode.assert_not_called()

    def test_tail_after_summary_is_still_masked(self):
        self.find.return_value = tree(*([self.other] * 129), control("隐藏", password=True))
        frame = self.observe()
        self.assertEqual(len(frame.snapshot.controls), 128)
        with Image.open(BytesIO(frame.detail.jpeg)) as im:
            self.assertLess(max(im.getpixel((480, 60))), 100)

    def test_strict_executors_cannot_reuse_a_masked_surface(self):
        self.find.return_value = tree(control("隐私", password=True))
        with self.assertRaises(DesktopError):
            d._scan(self.api, SOURCE.hwnd, RECT, True, complete=True)
        self.grab.assert_not_called()

    def test_monitor_masks_only_visible_pixels_of_each_layer(self):
        self.find.return_value = tree(control(CREDENTIAL), self.other)
        layer = watch._Layer(30, (0, 0, 1800, 300), (21, "公开资料"), True)
        with (patch.object(monitors, "monitor", return_value=(RECT, "测试显示器")),
              patch.object(watch, "_layers", return_value=[layer]),
              patch.object(watch, "_monitor_pixels", side_effect=lambda _: self.raw.copy())):
            for operating in (False, True):
                frame = watch._screen(self.api, watch.Source(monitor=8, interactive=operating), RECT, Event(), 1)
                self.assertNotIn(CREDENTIAL, frame.text)
                with Image.open(BytesIO(base64.b64decode(frame.image))) as image:
                    self.assertLess(max(image.getpixel((490, 55))), 100)
                    self.assertGreater(min(image.getpixel((810, 140))), 220)
                if operating:
                    self.assertIn("笔刷预览", frame.text)
                    with self.assertRaises(DesktopError):
                        frame.snapshot.at((-350, 190))
                    with Image.open(BytesIO(frame.snapshot.reference)) as image:
                        self.assertLess(max(image.getpixel((590, 90))), 100)
                else:
                    self.assertIsNone(frame.snapshot)
            self.assertEqual(self.find.call_count, 4)
            # 不能定位时只封闭该窗口的可见部分。
            self.find.return_value = tree(control(CREDENTIAL, (0,0,0,0)))
            mask = watch._privacy_mask(self.api, [layer], self.raw.size, Event(), origin=RECT[:2])
            self.assertEqual(mask.getextrema(), (255,255))

    def test_group_keeps_sibling_usable_and_respects_client_boundaries(self):
        from nowtime.adapters.windows.workspace import combine
        self.find.return_value = tree(control(CREDENTIAL), self.other)
        before = self.observe()
        peer = replace(SOURCE, hwnd=50, pid=38, title="另一个窗口")
        plain = replace(before.snapshot, hwnd=50, pid=38, title=peer.title, redactions=(),
                        image=d._jpeg(Image.new("RGB", self.raw.size, "white")))
        group = combine(replace(SOURCE, peers=(peer,)), (before.snapshot, plain), before.created)
        self.assertNotIn(CREDENTIAL, group.text)
        self.assertTrue(group.redactions)
        with self.assertRaises(DesktopError):
            group.resolve(dict(type="click", x=300, y=150))
        self.assertEqual(group.resolve(dict(type="click", x=300, y=700))[0].hwnd, 50)
        with Image.open(BytesIO(base64.b64decode(group.image))) as image:
            self.assertLess(max(image.getpixel((450, 60))), 100)
            self.assertGreater(min(image.getpixel((450, 350))), 220)
