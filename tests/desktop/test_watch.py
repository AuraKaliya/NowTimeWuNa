"""The monitor path is always synthetic. Optional window tests use an owned fixture only."""

from nowtime.adapters.windows import monitors
import base64
import os
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import win32con
import win32gui
import win32process
from PIL import Image

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import watch as v

WIN = v.Source(10, "私有标题", 19, False)
DISPLAY = v.Source(monitor=42)
RECT = (-200, 20, 0, 120)


def _frame(version, text="示例", image=None):
    return v.Frame(version, time.monotonic(), False, image, text, None, RECT, "不外发")


def _snap(role=50002, name="自动换行", image="image"):
    node = d.Control(
        role, "控件", name, (10, 10, 40, 40), (3, 4), True, False, False if role == 50002 else None
    )
    return d.Snapshot(WIN.hwnd, WIN.title, WIN.pid, (0, 0, 200, 100), (node,), image, time.monotonic())


class ScopeTests(unittest.TestCase):
    def test_scope(self):
        for args in (
            {},
            dict(hwnd=12, pid=3),
            dict(hwnd=12, title="name", pid=3, monitor=42),
            dict(monitor=1, vision=False),
        ):
            with self.assertRaises(d.DesktopError):
                v.Source(**args)
        self.assertTrue(d.same_title("草稿", "* 草稿"))
        self.assertTrue(d.same_title("*草稿", "草稿"))
        self.assertFalse(d.same_title("草稿", "另一个"))
        self.assertFalse(d.same_title("草稿", "**草稿"))

    def test_document_modified_marker(self):
        """仅相同文档与大小的中段未保存标记可以改变。"""
        clean = "scene.ora (1.2 MiB)  - Krita"
        dirty = "scene.ora (1.2 MiB) * - Krita"
        self.assertTrue(d.same_title(clean, dirty))
        self.assertTrue(d.same_title(dirty, clean))
        self.assertTrue(d.same_title(d._clean(clean), d._clean(dirty)))
        for other in (dirty.replace("1.2", "2.4"), dirty.replace("scene", "other"),
                      dirty.replace("Krita", "editor"), dirty.replace("*", "**")):
            self.assertFalse(d.same_title(clean, other))

    def test_window_reuse_fails_before_observing(self):
        with (
            patch.object(d, "_target", return_value=(WIN.pid + 1, WIN.title)),
            patch.object(d, "_scan") as scan,
            patch.object(d, "_capture") as capture,
        ):
            with self.assertRaises(d.DesktopError):
                v._sample(None, WIN, None, threading.Event(), 4)
            scan.assert_not_called()
            capture.assert_not_called()

    def test_window_text_never_reads_pixels(self):
        with (
            patch.object(d, "_target", return_value=(WIN.pid, "*" + WIN.title)),
            patch.object(d, "_rect", return_value=RECT),
            patch.object(d, "_scan", return_value=()),
            patch.object(d, "_capture") as capture,
            patch.object(v, "_monitor_pixels") as monitor,
        ):
            frame = v._sample(None, WIN, None, threading.Event(), 4)
            self.assertEqual(frame.snapshot.hwnd, WIN.hwnd)
            self.assertIsNone(frame.image)
            self.assertNotIn(WIN.title, repr(frame))
            capture.assert_not_called()
            monitor.assert_not_called()

    def test_only_selected_monitor_and_masked_layers(self):
        # Simulate a safe foreground window partly covering a password window,
        # then our own overlay and a new popup appearing during capture.
        front = v._Layer(2, (0, 0, 110, 100), (4, "公开窗口"), True)
        back = v._Layer(3, (0, 0, 150, 100), (5, "敏感字段"), True)
        own = v._Layer(4, (0, 0, 35, 40), None)
        popup = v._Layer(5, (150, 65, 200, 100), None)
        before = [own, front, back]
        with (
            patch.object(monitors, "monitor", return_value=(RECT, "显示器 A")),
            patch.object(v, "_layers", side_effect=(before, [*before, popup])),
            patch.object(monitors, "protected", side_effect=lambda _, hwnd: hwnd == 3),
            patch.object(
                v, "_monitor_pixels", return_value=Image.new("RGB", (200, 100), "white")
            ) as grab,
        ):
            frame = v._sample(None, DISPLAY, RECT, threading.Event(), 1)
        grab.assert_called_once_with(RECT)
        self.assertIsNone(frame.snapshot)
        self.assertNotIn("敏感字段", frame.text)
        self.assertNotIn(frame.image, repr(frame))
        with Image.open(BytesIO(base64.b64decode(frame.image))) as im:
            for p in ((15, 20), (130, 45), (175, 85)):
                self.assertLess(max(im.getpixel(p)), 100)
            for p in ((68, 50), (178, 20)):
                self.assertGreater(min(im.getpixel(p)), 220)

    def test_native_blit_reads_only_synthetic_dc(self):
        # Simulate a display DC using our own 40x30 memory surface.
        copied = []

        def paint(dest):
            win32gui.PatBlt(dest, 6, 4, 16, 16, win32con.WHITENESS)
            with patch.object(v.gui, "GetDC", return_value=dest), patch.object(v.gui, "ReleaseDC"):
                copied.append(v._monitor_pixels((6, 4, 22, 20)))

        d._bitmap((0, 0, 40, 30), paint)
        self.assertEqual(copied[0].size, (16, 16))
        self.assertEqual(copied[0].getextrema(), ((255, 255),) * 3)

    def test_display_read_error_preserves_only_the_same_grant(self):
        """短时设备忙可以等待，系统明确拒绝访问必须终止。"""
        with (patch.object(monitors, "monitor", return_value=(RECT, "测试显示器")),
              patch.object(v, "_layers", return_value=[]),
              patch.object(v, "_monitor_pixels", side_effect=(OSError("设备忙"), PermissionError("无权限")))):
            with self.assertRaises(d.FrameMoved):
                v._sample(None, DISPLAY, RECT, threading.Event(), 1)
            with self.assertRaises(d.DesktopError) as result:
                v._sample(None, DISPLAY, RECT, threading.Event(), 2)
            self.assertNotIsInstance(result.exception, d.FrameMoved)

    def test_display_changes_abort(self):
        with (
            patch.object(monitors, "monitor", return_value=((0, 0, 10, 10), "其他屏幕")),
            patch.object(v, "_monitor_pixels") as grab,
        ):
            with self.assertRaises(d.DesktopError):
                v._sample(None, DISPLAY, RECT, threading.Event(), 1)
            grab.assert_not_called()

    def test_monitor_index_uses_real_handle(self):
        with patch.object(monitors.win32api, "EnumDisplayMonitors", return_value=[(42, None, RECT)]):
            self.assertEqual(v.list_monitors(), [(42, "显示器 1 · 200 × 100")])
            self.assertEqual(monitors.monitor(42)[0], RECT)
            with self.assertRaises(d.DesktopError):
                monitors.monitor(1)

    def test_mask_failure_is_private(self):
        with patch.object(d, "_UI", None):
            self.assertTrue(monitors.protected(None, 1))


class SamplingTests(unittest.TestCase):
    def test_stale_cache_and_visual_changes(self):
        screen = Image.new("RGB", (128, 72), "white")
        same = screen.copy()
        same.putpixel((2, 3), (0, 0, 0))
        self.assertFalse(v._different(screen, same))
        same.paste("red", (40, 20, 64, 50))
        self.assertTrue(v._different(screen, same))
        frame = _frame(1, image=d._jpeg(same))
        self.assertEqual(v._thumbnail(frame).size, (128, 72))

    def test_changes_only_history_is_bounded_and_released(self):
        done = threading.Event()
        events = []

        def sample(api, source, scope, stop, version):
            return _frame(version, text=str(version // 2))

        def callback(kind, frame):
            events.append((kind, frame))
            if frame.version >= 16:
                done.set()

        watch = v.Watch(WIN, callback)
        with (
            patch.object(d, "_session"),
            patch.object(v, "_sample", sample),
            patch.object(v, "_PERIOD", 0.005),
        ):
            watch.start()
            try:
                self.assertTrue(done.wait(2))
                self.assertTrue(events[0][1].changed)
                self.assertFalse(events[2][1].changed)
                history = watch.history()
                self.assertEqual(len(history), 6)
                self.assertTrue(all(f.changed and f.version % 2 == 0 for f in history))
                self.assertIsNotNone(watch.latest())
                self.assertIsNone(watch.latest(max_age=0))
            finally:
                watch.close()
                self.assertTrue(watch.wait_closed())
        self.assertIsNone(watch.latest())
        self.assertFalse(watch.history())
        with self.assertRaises(d.DesktopError):
            watch.start()

    def test_close_during_capture_drops_late_result(self):
        ready, release = threading.Event(), threading.Event()
        events = []

        def slow(*_):
            ready.set()
            release.wait(2)
            return _frame(1)

        with patch.object(d, "_session"), patch.object(v, "_sample", slow):
            watch = v.Watch(WIN, lambda *e: events.append(e)).start()
            self.assertTrue(ready.wait(1))
            watch.close()
            release.set()
            self.assertTrue(watch.wait_closed())
        self.assertEqual(events, [])

    def test_visible_scan_does_not_stop_at_summary(self):
        """单次缓存分批核验，128 是摘要容量。敏感字段和禁止操作项在末尾仍须拦截。"""
        api, ui = Mock(), Mock()
        root = api.ElementFromHandle.return_value
        root.CurrentNativeWindowHandle = 0
        root.CurrentIsPassword = False
        root.CurrentName = "普通窗口"
        cache = root.FindAllBuildCache.return_value
        box = Mock(left=-180, top=32, right=-150, bottom=53)
        node = Mock(CachedNativeWindowHandle=0, CachedProcessId=19, CachedIsPassword=False,
                    CachedName="普通条目", CachedBoundingRectangle=box, CachedControlType=50000,
                    CachedLocalizedControlType="按钮", CachedIsEnabled=True)
        node.GetCachedPropertyValue.return_value = (91, 82)
        blocked = Mock(wraps=node, CachedNativeWindowHandle=0, CachedProcessId=19, CachedIsPassword=False,
                       CachedName="删除", CachedBoundingRectangle=box, CachedControlType=50000,
                       CachedLocalizedControlType="按钮", CachedIsEnabled=True)
        blocked.GetCachedPropertyValue.return_value = (91, 83)
        with (patch.object(d, "_UI", ui),
              patch.object(d.win32process, "GetWindowThreadProcessId", return_value=(4,19))):
            for n in (127, 128, 129, 1399, 1400, 1401):
                with self.subTest(size=n):
                    cache.Length = n
                    cache.GetElement.side_effect = lambda index: node if index < n-1 else blocked
                    coverage = []
                    self.assertEqual(len(d._scan(api, 10, RECT, True, coverage=coverage)), min(n, 128))
                    all_items = d._scan(api, 10, RECT, True, complete=True, coverage=coverage)
                    self.assertEqual(coverage, ["部分" if n > 128 else "可见范围", "可见范围"])
                    self.assertEqual(len(all_items), n)
                    self.assertTrue(all_items[-1].blocked)
                    blocked.CachedIsPassword = True
                    for complete in (False, True):
                        with self.assertRaisesRegex(d.DesktopError, "敏感"):
                            d._scan(api, 10, RECT, True, complete=complete)
                    blocked.CachedIsPassword = False

    def test_single_image_requires_post_capture_guard(self):
        """单次普通视觉观察与多分辨率取景一样，截图后若新增敏感字段必须丢弃。"""
        with (patch.object(d, "_target", return_value=(WIN.pid, WIN.title)),
              patch.object(d, "_rect", return_value=RECT),
              patch.object(d, "_client_pixels", return_value=Image.new("RGB", (100, 100))) as pixels,
              patch.object(d, "_scan", side_effect=[(), d.DesktopError("新增敏感字段")]) as scan):
            with self.assertRaisesRegex(d.DesktopError, "敏感"):
                d._observe(None, WIN.hwnd, True, expected=WIN)
            pixels.assert_called_once()
            self.assertEqual(scan.call_count, 2)

    def test_visible_scan_cancel_and_expiry(self):
        """大窗口读数可在批内中止，超时不能将前半截作为完整证据。"""
        stop = threading.Event()
        batch = d._indices(Mock(Length=1401), True, stop, time.monotonic())
        self.assertEqual(next(batch), 0)
        stop.set()
        with self.assertRaisesRegex(d.DesktopError, "已取消"):
            list(batch)
        with patch.object(d.time, "monotonic", return_value=4), self.assertRaises(d.FrameMoved):
            list(d._indices(Mock(Length=1401), True, None, 2))

    def test_rebuild_only_failed_read_cache(self):
        """工具切换时只重取只读缓存，权限错误、树上限和持续故障不能放行。"""
        api, ui = Mock(), Mock()
        root = api.ElementFromHandle.return_value
        root.CurrentNativeWindowHandle = 0
        root.CurrentIsPassword = False
        root.CurrentName = "sample"
        read = root.FindAllBuildCache
        fail = d.comtypes.COMError(-2147467259, "繁忙", None)
        denied = d.comtypes.COMError(-2147024891, "拒绝访问", None)
        with (patch.object(d, "_UI", ui), patch.object(d.time, "sleep"),
              patch.object(d.win32process, "GetWindowThreadProcessId", return_value=(4,19))):
            read.side_effect = [fail, Mock(Length=0), Mock(Length=d._SCAN_LIMIT + 1)]
            self.assertEqual(d._scan(api, 10, RECT, True, complete=True), ())
            self.assertEqual(read.call_count, 2)
            with self.assertRaisesRegex(d.DesktopError, "过多"):
                d._scan(api, 10, RECT, True, complete=True)
            for error, attempts in ((fail, 3), (denied, 1)):
                read.reset_mock()
                read.side_effect = error
                with self.assertRaises(d.comtypes.COMError):
                    d._scan(api, 10, RECT, True, complete=True)
                self.assertEqual(read.call_count, attempts)

    def test_expired_cached_control_discards_the_sample(self):
        """浏览器重新渲染时节点可能在读缓存前失效。整帧重采，不沿用先前控件或拍照。"""
        stale = d.comtypes.COMError(-2147220991, "过期", None)
        other = d.comtypes.COMError(-2147024891, "拒绝访问", None)
        with (patch.object(d, "_target", return_value=(WIN.pid, WIN.title)),
              patch.object(d, "_rect", return_value=RECT),
              patch.object(d, "_scan", side_effect=[stale, other]),
              patch.object(d, "_capture") as capture):
            with self.assertRaises(d.FrameMoved):
                d._observe(None, WIN.hwnd, True, expected=WIN)
            with self.assertRaises(d.comtypes.COMError):
                d._observe(None, WIN.hwnd, True, expected=WIN)
            capture.assert_not_called()

    def test_moved_frames_are_skipped(self):
        events = []
        with (
            patch.object(d, "_session"),
            patch.object(v, "_sample", side_effect=[d.FrameMoved(), _frame(1), d.DesktopError("结束")]),
        ):
            watch = v.Watch(WIN, lambda *e: events.append(e)).start()
            self.assertTrue(watch.wait_closed(2))
        self.assertEqual([kind for kind, _ in events], ["frame", "error"])

    def test_watchdog_clears_frames(self):
        """超时使临时帧和历史失效。迟到返回不发布，不补开线程，再取同源新帧。"""
        entered, release, recovered = threading.Event(), threading.Event(), threading.Event()
        events, workers = [], set()

        def slow(*args):
            """使用事件控制真正的发布顺序。"""
            workers.add(threading.get_ident())
            if not entered.is_set():
                entered.set()
                release.wait(2)
                return _frame(1, "过时")
            return _frame(args[-1], "重新核对")

        def notify(kind, value):
            """捕获异常和帧，检查没有收到过时图像。"""
            events.append((kind, value))
            recovered.set()

        with (patch.object(d, "_session"), patch.object(v, "_sample", slow),
              patch.object(v, "_TIMEOUT", .06)):
            feed = v.Watch(WIN, notify).start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertFalse(recovered.wait(.32))
                self.assertFalse(feed._stop.is_set())
                self.assertIsNone(feed.latest())
                self.assertFalse(feed.history())
                self.assertIn("超时", feed.wait_reason)
                release.set()
                self.assertTrue(recovered.wait(1))
                self.assertEqual(len(workers), 1)
                self.assertEqual({(k, f.text) for k, f in events}, {("frame", "重新核对")})
                self.assertFalse(feed.wait_reason)
            finally:
                release.set()
                feed.close()
                self.assertTrue(feed.wait_closed())

    def test_error_ends_share_and_clears_history(self):
        events = []
        with (
            patch.object(d, "_session"),
            patch.object(v, "_sample", side_effect=[_frame(1), d.DesktopError("失效")]),
        ):
            watch = v.Watch(WIN, lambda *e: events.append(e)).start()
            self.assertTrue(watch.wait_closed(2))
        self.assertEqual([k for k, _ in events], ["frame", "error"])
        self.assertEqual(watch.history(), ())
        self.assertIsNone(watch.latest())


class OperationTests(unittest.TestCase):
    def test_auto_is_strict_allowlist(self):
        click = {"type": "click", "id": 1}
        s = _snap()
        self.assertFalse(
            d.auto_allowed(replace(s, controls=(replace(s.controls[0], checked=None),)), click)
        )
        for role, name, result in (
            (50002, "自动换行", True),
            (50007, "列表", True),
            (50007, "列表并授权", False),
            (50000, "列表", False),
            (50002, "同意", False),
            (50002, "", False),
        ):
            self.assertEqual(d.auto_allowed(_snap(role, name), click), result)
        for action in [
            {"type": "click", "x": 1, "y": 1},
            {"type": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": 3},
            {"type": "type", "id": 1, "text": "一句话"},
            {"type": "key", "key": "ctrl+a"},
            {"type": "key", "key": "enter"},
            {"type": "key", "key": "up", "text": "??"},
        ]:
            self.assertFalse(d.auto_allowed(_snap(50004), action))
        self.assertTrue(d.auto_allowed(_snap(50004), {"type": "key", "key": "left"}))
        scroll = {"type": "scroll", "x": 50, "y": 50, "steps": 2}
        self.assertFalse(d.auto_allowed(_snap(image=None), scroll))
        self.assertTrue(d.auto_allowed(_snap(), scroll))
        self.assertFalse(d.auto_allowed(replace(_snap(), created=0), click))
        with patch.object(d, "_session") as session, self.assertRaises(d.DesktopError):
            d.execute(_snap(50000), click, auto=True)
        session.assert_not_called()

    def test_auto_never_reclaims_focus(self):
        s = _snap()
        with (
            patch.object(d, "_session"),
            patch.object(d, "_target", return_value=(s.pid, s.title)),
            patch.object(d, "_rect", return_value=s.rect),
            patch.object(d.gui, "GetForegroundWindow", return_value=44),
            patch.object(d.gui, "SetForegroundWindow") as activate,
            patch.object(d, "_send") as send,
            self.assertRaises(d.DesktopError),
        ):
            d.execute(s, {"type": "key", "key": "up"}, auto=True)
        activate.assert_not_called()
        send.assert_not_called()

    def test_cancel_between_unicode_batches(self):
        stop = threading.Event()
        text = "1234567🫧请勿继续"
        recovered = []

        def consume(length, events, size):
            raw = b"".join(int(e.body.keyboard.scan).to_bytes(2, "little") for e in events[::2])
            recovered.append(raw.decode("utf-16le"))
            stop.set()
            return length

        with patch.object(d, "_focus"), patch.object(d, "_user") as api:
            api.SendInput.side_effect = consume
            with self.assertRaises(d.DesktopError):
                d._type(None, _snap(), None, text, stop)
        self.assertEqual(recovered, [text[:8]])


@unittest.skipUnless(os.getenv("NOWTIME_WATCH_FIXTURE") == "1", "仅在专用窗口中测试")
class OwnedWindowTest(unittest.TestCase):
    def test_stream(self):
        app = subprocess.Popen(
            [sys.executable, str(Path(__file__).parent / "fixtures/practice.py"), "--window"],
            stdout=subprocess.PIPE,
            text=True,
        )
        hwnd, pid = map(int, app.stdout.readline().split())
        stream = None

        def ours():
            return (
                win32gui.IsWindow(hwnd)
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32gui.GetClassName(hwnd) == "NowTimeUiTest"
            )

        try:
            self.assertTrue(ours())
            source = v.Source(hwnd, "NowTime · 操作验证", pid, True)
            ready = threading.Event()
            received = []

            def note(kind, frame):
                if kind == "error":
                    ready.set()
                    return
                received.append((frame.created, frame.changed))
                if len(received) >= 14:
                    ready.set()

            with patch.object(v, "_monitor_pixels", side_effect=AssertionError("禁止读取屏幕")):
                stream = v.Watch(source, note).start()
                self.assertTrue(ready.wait(6))
                self.assertGreaterEqual(len(received), 14)
                fps = (len(received) - 1) / (received[-1][0] - received[0][0])
                print(f"Dedicated window {fps:.2f} FPS")
                self.assertGreater(fps, 3.0)
                self.assertIsNotNone(stream.latest().image)
                self.assertIn("测试按钮", stream.latest().text)
                self.assertTrue(any(not v for _, v in received))
        finally:
            if stream:
                stream.close()
                self.assertTrue(stream.wait_closed(3))
            if ours():
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            app.wait(timeout=4)
            app.stdout.close()
