"""Bounded, local-only screen observation. Only explicitly authorized clients are actionable."""

from __future__ import annotations

from nowtime.adapters.windows import input_focus, monitors, privacy
from nowtime.adapters.windows.monitors import list_monitors as list_monitors
import base64
import ctypes as c
import json
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from ctypes import wintypes as w
from dataclasses import dataclass, field, replace
from io import BytesIO

import pywintypes
import win32gui as gui
import win32process
from PIL import Image, ImageChops, ImageDraw

from nowtime.adapters.windows import foreground as d
from nowtime.application.actions import pointer as virtual_pointer

from nowtime.core.observation import Source, Frame, Rect, WindowDetail

_PERIOD = 0.2
_TIMEOUT = 4.0
_HISTORY = 20.0
_MASK = privacy.COLOR


@dataclass(frozen=True)
class _Layer:
    hwnd: int
    box: Rect
    identity: tuple[int, str] | None = field(repr=False)
    opaque: bool = False


def _layers(rect: Rect) -> list[_Layer]:
    """Collect local occlusion bounds in Z order. Never expose window names here."""
    layers = []
    x, y, right, bottom = rect

    def visit(hwnd, _):
        if not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd):
            return True
        if virtual_pointer.is_overlay(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
            return True
        cloaked = w.DWORD()
        d._dwm.DwmGetWindowAttribute(hwnd, 14, c.byref(cloaked), c.sizeof(cloaked))
        if cloaked.value:
            return True
        left, top, right_edge, bottom_edge = gui.GetWindowRect(hwnd)
        if left >= right or top >= bottom or right_edge <= x or bottom_edge <= y:
            return True
        if gui.GetClassName(hwnd) in {"Progman", "WorkerW"}:
            return True
        box = (
            max(left, x) - x,
            max(top, y) - y,
            min(right_edge, right) - x,
            min(bottom_edge, bottom) - y,
        )
        target = None
        try:
            if win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid():
                target = d._target(hwnd)
        except (d.DesktopError, pywintypes.error, OSError):
            pass
        # Never count layered or transparent overlays as hiding windows behind them.
        opaque = not (gui.GetWindowLong(hwnd, -20) & (0x80000 | 0x20))
        layers.append(_Layer(hwnd, box, target, opaque))
        return True

    try:
        gui.EnumWindows(visit, None)
    except (pywintypes.error, OSError):
        raise d.FrameMoved("屏幕上的窗口正在切换。") from None
    return layers


def _privacy_mask(api, layers, size, stop, *, origin=(0, 0), inspected=None):
    # Build a mask top-down. An obscured app must not hide an unrelated app above it.
    mask = Image.new("L", size)
    covered = Image.new("L", size)
    draw = ImageDraw.Draw(covered)
    for layer in layers:
        d._checkpoint(stop)
        bounds = layer.box
        left, top, right_edge, bottom_edge = bounds
        if right_edge <= left or bottom_edge <= top or covered.crop(bounds).getextrema()[0] == 255:
            continue
        check = monitors.protected(api, layer.hwnd) if layer.identity else True
        if isinstance(check, monitors.Inspection):
            if inspected is not None:
                inspected[layer.hwnd] = check
            # 屏幕原点可能是负数。只遮本屏、当前图层实际可见的交集。
            x, y = origin
            for l, t, r, b in check.boxes:
                part = max(left, l-x), max(top, t-y), min(right_edge, r-x), min(bottom_edge, b-y)
                if part[0] < part[2] and part[1] < part[3]:
                    mask.paste(255, part, ImageChops.invert(covered.crop(part)))
        elif check:
            mask.paste(255, bounds, ImageChops.invert(covered.crop(bounds)))
        if layer.opaque and right_edge - left > 18 and bottom_edge - top > 18:
            # Allow for rounded corners and invisible resize margins.
            draw.rectangle((left + 8, top + 8, right_edge - 9, bottom_edge - 9), fill=255)
    return mask


def _monitor_pixels(rect: Rect):
    left, top, right, bottom = rect
    blit = c.WinDLL("gdi32", use_last_error=True).BitBlt
    blit.argtypes = [w.HDC, c.c_int, c.c_int, c.c_int, c.c_int, w.HDC, c.c_int, c.c_int, w.DWORD]

    def paint(dest):
        dc = gui.GetDC(0)
        try:
            c.set_last_error(0)
            if not blit(dest, 0, 0, right - left, bottom - top, dc, left, top, 0x40CC0020):
                if c.get_last_error() == 5:
                    raise PermissionError("屏幕读取权限已被拒绝。")
                raise d.DesktopError("无法读取选定显示器，请检查屏幕权限。")
        finally:
            gui.ReleaseDC(0, dc)

    return d._bitmap(rect, paint)


def _screen(api, source, expected, stop, version):
    rect, title = monitors.monitor(source.monitor)
    if rect != expected:
        raise d.DesktopError("所选显示器的位置或分辨率发生变化，请重新选择。")
    captured_at = time.monotonic()
    layers = _layers(rect)
    inspected = {}
    mask = _privacy_mask(api, layers, (rect[2] - rect[0], rect[3] - rect[1]), stop,
                         origin=rect[:2], inspected=inspected if source.interactive else None)
    bound = None
    if source.interactive:
        from nowtime.adapters.windows.displays import catalog, present

        bound = catalog(api, source.monitor, rect, title, captured_at, layers, mask, stop, inspected=inspected)
    d._checkpoint(stop)
    try:
        image = _monitor_pixels(rect)
    except (pywintypes.error, OSError, d.DesktopError) as exc:
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
            raise d.DesktopError("屏幕读取权限已被拒绝，请检查后重新选择。") from exc
        # 显示器暂时不可读时重试原来源。拔出或布局改变仍须重新选择。
        if monitors.monitor(source.monitor)[0] != expected:
            raise d.DesktopError("显示器配置已改变，请重新选择。") from exc
        raise d.FrameMoved("暂时无法读取显示器。") from exc
    d._checkpoint(stop)
    if monitors.monitor(source.monitor)[0] != rect:
        raise d.DesktopError("显示器配置已改变，观察已停止。")
    # Fail closed around newly opened, repositioned, renamed or reordered overlays.
    after = _layers(rect)
    if layers != after:
        # 仅一个局部浮层移动时，遮住前后两处。重排影响遮挡关系，必须整帧重采。
        common = [layer for layer in layers if layer in after]
        stable = {layer.hwnd for layer in common if layer.identity}
        if source.interactive and (not stable or common != [layer for layer in after if layer in layers]):
            raise d.FrameMoved("屏幕上的窗口正在变化。")
        for layer in (*layers, *after):
            if layer not in common or (not source.interactive and layers.index(layer) != after.index(layer)):
                mask.paste(255, layer.box)
        if bound is not None:
            from nowtime.adapters.windows.displays import stable_regions

            bound = stable_regions(bound, mask, stable)
    # Password fields may appear without changing the HWND, title or Z order.
    # Never release a frame with a new protected region or stale control list.
    rechecked = _privacy_mask(api, after, image.size, stop, origin=rect[:2])
    if ImageChops.subtract(rechecked, mask).getbbox():
        if source.interactive:
            raise d.FrameMoved("屏幕隐私区域正在变化。")
        mask = ImageChops.lighter(mask, rechecked)
    image.paste(_MASK, (0, 0, *image.size), mask)
    if bound is not None:
        snap = present(bound, image)
        return Frame(version, captured_at, False, snap.image, snap.text, snap, rect, title,
                     screen_mask=snap.denied if mask.getbbox() else b"")
    text = json.dumps({"显示器": title, "范围": "只读，深灰遮罩区域不可见"}, ensure_ascii=False)
    protected = mask.convert("1", dither=Image.Dither.NONE).tobytes() if mask.getbbox() else b""
    return Frame(version, captured_at, False, d._jpeg(image), text, None, rect, title, screen_mask=protected)


@dataclass(frozen=True)
class _Bound:
    """跨重试保留固定成员与跟随弹窗原有的身份检查。"""

    scope: object
    fixed: tuple


def _sample(api, source, expected, stop, version):
    if source.monitor:
        return _screen(api, source, expected, stop, version)
    fixed = ()
    if isinstance(expected, _Bound):
        fixed, expected = expected.fixed, expected.scope
        for guard in fixed:
            guard.verify()
    detail = None
    if source.peers:
        snap = expected.sample(api, source.vision, stop)
    elif source.follow:
        snap = expected.sample(api, source.vision, stop, observe=d._observe)
    else:
        # 仅固定单窗保留同帧细节。文字授权、弹窗、整屏及窗口组沿用原采集方式。
        with BytesIO() as data:
            snap = d._observe(api, source.hwnd, source.vision, expected=source, stop=stop,
                              detail=data if source.vision else None)
            if snap.image and source.vision:
                detail = WindowDetail(snap, data.getvalue())
    for guard in fixed:
        guard.verify()
    return Frame(version, snap.created, False, snap.image, snap.text, snap, snap.rect, snap.title, detail=detail)


def _thumbnail(frame, size=(128, 72)):
    """在授权概览上取样比较，不解码或复制原尺寸附图。"""
    if not frame.image:
        return None
    with Image.open(BytesIO(base64.b64decode(frame.image)), formats=["JPEG"]) as im:
        im.draft("RGB", size)
        return im.convert("RGB").resize(size, Image.Resampling.BILINEAR)


def _different(a, b):
    if a is None or b is None:
        return a is not b
    # Ignore JPEG noise and small blinking carets, keep localized/color-only changes.
    hist = ImageChops.difference(a, b).histogram()
    return any(sum(hist[i + 19 : i + 256]) >= 20 for i in (0, 256, 512))


def _local_change(previous, current):
    """捕捉全局缩图容易漏掉的小图标变化。空闲、细插入符或散布的压缩噪声不触发。"""
    if not previous.detail or not current.detail or previous.image == current.image:
        return False
    a, b = (_thumbnail(f, (720, 405)) for f in (previous, current))
    red, green, blue = ImageChops.difference(a, b).split()
    delta = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    mask = delta.point(lambda n: 255 if n >= 40 else 0)
    box = mask.getbbox()
    if not box:
        return False
    width, height = box[2] - box[0], box[3] - box[1]
    return 3 <= width <= 180 and 3 <= height <= 144 and mask.histogram()[255] >= 8


class Watch:
    """One source per instance. No backlog: newest sample and six recent changes."""

    def __init__(self, source: Source, on_event: Callable):
        self.source = source
        self._observe_input = False
        self._control = False
        self._visits = None
        self._inspect = None
        self._emit = on_event
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._latest: Frame | None = None
        self._changes: deque[Frame] = deque(maxlen=6)
        self._deadline = 0.0
        self._reason = ""
        self._continuity = 0
        self._expired = 0.0
        self._worker = threading.Thread(target=self._run, name="Windows observer", daemon=True)
        self._timer = threading.Thread(target=self._watchdog, name="Observer timeout", daemon=True)

    def enable_control(self):
        """前台观察区分窗口激活和用户接管，实际输入由控制会话监听。"""
        self._control = True

    def inspect_objects(self, inspect):
        """所有自主会话核对输入，只在单窗启用专用对象观察。"""
        self._observe_input = True
        if not self.source.monitor and not self.source.peers and not self.source.follow:
            self._inspect = inspect

    def start(self):
        with self._lock:
            if self._stop.is_set() or self._deadline:
                raise d.DesktopError("每次开始共享请重新选择目标。")
            self._deadline = time.monotonic() + _TIMEOUT
            self._worker.start()
            self._timer.start()
        return self

    @property
    def wait_reason(self):
        """界面只读取受控提示，避免把窗口原文或异常堆栈作为共享状态。"""
        with self._lock:
            return self._reason

    def _pause(self, reason):
        """持锁撤回缓存，保留授权与唯一工作线程。连续失败只产生一次断点。"""
        self._latest = None
        self._changes.clear()
        if not self._reason:
            self._continuity += 1
        self._reason = reason

    def _clear(self):
        self._stop.set()
        self._reason = ""
        self._wake.set()
        self._latest = None
        self._changes.clear()

    def close(self):
        with self._lock:
            self._clear()

    def refresh(self):
        """Coalesce demand for a post-action frame without polling at higher FPS."""
        self._wake.set()

    def wait_closed(self, timeout=1.0) -> bool:
        deadline = time.monotonic() + timeout
        for worker in (self._worker, self._timer):
            if worker.is_alive() and threading.current_thread() != worker:
                worker.join(max(0.0, deadline - time.monotonic()))
        return not self._worker.is_alive() and not self._timer.is_alive()

    def latest(self, max_age=2.0) -> Frame | None:
        """图像和控件保持同一帧，接管历史补入取帧前已收到的通知。"""
        with self._lock:
            f = self._latest
            if not f or time.monotonic() - f.created >= max_age:
                return None
            return self._visits.apply(f) if self._visits else f

    def _expire(self, now):
        while self._changes and now - self._changes[0].created > _HISTORY:
            self._changes.popleft()

    def history(self) -> tuple[Frame, ...]:
        with self._lock:
            self._expire(time.monotonic())
            return tuple(self._changes)

    def _fail(self, message):
        with self._lock:
            if self._stop.is_set():
                return
            self._clear()
        self._emit("error", message)

    def _watchdog(self):
        """原生采集可能卡在操作系统内。先停止发布，等原调用退出，绝不并发补开。"""
        while not self._stop.wait(min(.25, _TIMEOUT)):
            with self._lock:
                now = time.monotonic()
                wake = False
                if now >= self._deadline and not self._stop.is_set():
                    wake = self._latest is not None
                    self._expired = now
                    self._pause("采集超时，等待原来源恢复")
                    self._deadline = now + _TIMEOUT
            if wake:
                self._emit("gap", None)

    def _retry(self, error, attempt):
        """只响应可恢复采样异常。退避期间保留停止入口，不接受另一个窗口替代。"""
        if isinstance(error, privacy.Hidden):
            reason = "隐私保护中，等待安全画面"
        elif isinstance(error, d.ScanLimit):
            reason = "控件过多，请缩小共享范围"
        elif isinstance(error, d.Unavailable):
            reason = "原窗口暂不可用，等待恢复"
        else:
            reason = "画面变化中，正在恢复"
        with self._lock:
            if self._stop.is_set():
                return
            wake = self._latest is not None
            self._pause(reason)
        if wake:
            self._emit("gap", None)
        delay = .15 if self.source.monitor else .06
        self._stop.wait(min(1., delay * 2**min(5, attempt)))

    def _run(self):
        try:
            with d._session() as api, input_focus.track(self.source, self._observe_input and not self._control, self._stop) as visits:
                self._visits = visits
                scope = monitors.monitor(self.source.monitor)[0] if self.source.monitor else None
                if self.source.peers:
                    from nowtime.adapters.windows.workspace import Windows

                    scope = Windows(self.source)
                elif self.source.follow:
                    from nowtime.adapters.windows.window_tree import Family

                    scope = Family(self.source.hwnd, self.source.pid, self.source.title)
                if not self.source.monitor:
                    from nowtime.adapters.windows.window_tree import Fixed
                    scope = _Bound(scope, tuple(Fixed(s) for s in (self.source, *self.source.peers) if not s.follow))
                version = failures = 0
                previous = baseline = prior = None
                while not self._stop.is_set():
                    self._wake.clear()
                    start = time.monotonic()
                    with self._lock:
                        self._deadline = start + _TIMEOUT
                    try:
                        frame = _sample(api, self.source, scope, self._stop, version + 1)
                    except d.FrameMoved as exc:
                        previous = baseline = None
                        self._retry(exc, failures)
                        failures += 1
                        continue
                    version += 1
                    if self._stop.is_set():
                        return
                    if frame.snapshot is not None and self._observe_input:
                        activity = (input_focus.activity(frame.snapshot, prior, control=True) if self._control
                                    else input_focus.activity(frame.snapshot, prior))
                        if visits:
                            activity = visits.merge(frame.snapshot, activity)
                        snapshot = replace(frame.snapshot, activity=activity)
                        if self._inspect and not self._stop.is_set():
                            from nowtime.adapters.windows.experience import identify
                            snapshot = replace(snapshot, capabilities=self._inspect(snapshot))
                            if not (self.source.follow or self.source.monitor or self.source.peers):
                                snapshot = replace(snapshot, software=identify(snapshot))
                        frame = replace(frame, snapshot=snapshot)
                    thumb = _thumbnail(frame)
                    changed = (
                        previous is None
                        or previous.text != frame.text
                        or previous.rect != frame.rect
                        or previous.title != frame.title
                        or getattr(previous.snapshot, "hwnd", None)
                        != getattr(frame.snapshot, "hwnd", None)
                        or getattr(previous.snapshot, "identities", None)
                        != getattr(frame.snapshot, "identities", None)
                        or _different(baseline, thumb)
                        or _local_change(previous, frame)
                    )
                    with self._lock:
                        if self._stop.is_set():
                            return
                        now = time.monotonic()
                        if start <= self._expired or now >= self._deadline:
                            self._pause("采集超时，等待原来源恢复")
                            previous = baseline = None
                            continue
                        if previous and previous.protection != frame.protection:
                            self._pause("隐私保护范围已更新")
                        if self._reason:
                            previous, changed = None, True
                        self._reason = ""
                        failures = 0
                        frame = replace(frame, changed=changed, continuity=self._continuity)
                        self._deadline = now + _TIMEOUT
                        self._expire(frame.created)
                        if changed:
                            baseline = thumb
                            # After a long idle period, retain the immediately preceding
                            # baseline as well as the new state for "what changed?".
                            if not self._changes and previous:
                                self._changes.append(replace(previous, changed=True))
                            self._changes.append(frame)
                        # 丢弃旧图不丢弃接管事实，迟到的采集不得替换最后一次有效活动。
                        if self._observe_input and frame.snapshot is not None:
                            prior = frame.snapshot.activity
                        self._latest = previous = frame
                    self._emit("frame", frame)
                    self._wake.wait(max(0.0, start + _PERIOD - time.monotonic()))
        except d.DesktopError as exc:
            self._fail(str(exc))
        except Exception:
            self._fail("无法继续观察，请重新选择共享范围。")


def observe_target(target, stop) -> Frame:
    """按需读取与持续观察交付相同的帧，只读显示器不构建操作对象。"""
    from nowtime.adapters.windows import foreground as desktop

    if target.monitor:
        from nowtime.adapters.windows import monitors

        with desktop._session() as api:
            return _screen(api, target, monitors.monitor(target.monitor)[0], stop, 1)
    snap = desktop.observe(target.hwnd, target.vision)
    if snap.pid != target.pid or not desktop.same_title(snap.title, target.title):
        raise ValueError("窗口标题或进程已变化，未发送窗口内容。请重新选择。")
    return Frame(1, snap.created, True, snap.image, snap.text, snap, snap.rect, snap.title)
