"""Bounded, local-only screen observation. Only explicitly authorized clients are actionable."""

from __future__ import annotations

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
import win32api
import win32gui as gui
import win32process
from PIL import Image, ImageChops, ImageDraw

from . import desktop as d
from . import virtual_pointer

Rect = tuple[int, int, int, int]
_PERIOD = 0.2
_TIMEOUT = 4.0
_HISTORY = 20.0
_MASK = (47, 49, 64)


@dataclass(frozen=True)
class Source:
    hwnd: int = 0
    title: str = field(default="", repr=False)
    pid: int = 0
    vision: bool = True
    monitor: int = 0
    follow: bool = False
    interactive: bool = False
    peers: tuple[Source, ...] = field(default=(), repr=False)

    def __post_init__(self):
        if (
            type(self.peers) is not tuple
            or self.peers
            and (
                not self.hwnd
                or len(self.peers) > 2
                or any(
                    not isinstance(s, Source) or not s.hwnd or s.peers or s.vision != self.vision
                    for s in self.peers
                )
                or len({self.hwnd, *(s.hwnd for s in self.peers)}) != 1 + len(self.peers)
            )
        ):
            raise d.DesktopError("请选择最多三个不同的窗口，且使用相同的画面设置。")
        if (
            bool(self.hwnd) == bool(self.monitor)
            or (self.follow and not self.hwnd)
            or (self.interactive and not self.monitor)
            or (self.hwnd and (not self.title or not self.pid))
            or (self.monitor and (self.pid or not self.vision))
        ):
            raise d.DesktopError("请选择一个有效的窗口或启用视觉后选择一块显示器。")


@dataclass(frozen=True)
class Frame:
    version: int
    created: float
    changed: bool
    image: str | None = field(repr=False)
    text: str = field(repr=False)
    snapshot: d.Snapshot | None = field(repr=False)
    rect: Rect
    title: str = field(default="", repr=False)
    autonomous: bool = False


def _monitors():
    return [
        (int(handle), tuple(rect), f"显示器 {i} · {rect[2] - rect[0]} × {rect[3] - rect[1]}")
        for i, (handle, _, rect) in enumerate(win32api.EnumDisplayMonitors(), 1)
    ]


def list_monitors() -> list[tuple[int, str]]:
    """Enumerate physical monitor bounds, without reading any pixels."""
    old = d._user.SetThreadDpiAwarenessContext(-4)
    try:
        return [(handle, title) for handle, _, title in _monitors()]
    finally:
        if old:
            d._user.SetThreadDpiAwarenessContext(old)


def _monitor(handle):
    for candidate, rect, title in _monitors():
        if candidate == handle:
            return rect, title
    raise d.DesktopError("所选显示器已断开，请重新选择。")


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


def _protected(api, hwnd: int):
    """Don't request UIA text or values for a monitor. Look for password controls only."""
    try:
        root = api.ElementFromHandle(hwnd)
        condition = api.CreatePropertyCondition(d._UI.UIA_IsPasswordPropertyId, True)
        return bool(root.FindFirst(d._UI.TreeScope_Descendants, condition))
    except Exception:
        return True


def _privacy_mask(api, layers, size, stop):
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
        if layer.identity is None or _protected(api, layer.hwnd):
            mask.paste(255, bounds, ImageChops.invert(covered.crop(bounds)))
        if layer.opaque and right_edge - left > 18 and bottom_edge - top > 18:
            # Allow for rounded corners and invisible resize margins.
            draw.rectangle((left + 8, top + 8, right_edge - 9, bottom_edge - 9), fill=255)
    return mask


def _monitor_pixels(rect: Rect):
    left, top, right, bottom = rect
    blit = c.windll.gdi32.BitBlt
    blit.argtypes = [w.HDC, c.c_int, c.c_int, c.c_int, c.c_int, w.HDC, c.c_int, c.c_int, w.DWORD]

    def paint(dest):
        dc = gui.GetDC(0)
        try:
            if not blit(dest, 0, 0, right - left, bottom - top, dc, left, top, 0x40CC0020):
                raise d.DesktopError("无法读取选定显示器，请检查屏幕权限。")
        finally:
            gui.ReleaseDC(0, dc)

    return d._bitmap(rect, paint)


def _screen(api, source, expected, stop, version):
    rect, title = _monitor(source.monitor)
    if rect != expected:
        raise d.DesktopError("所选显示器的位置或分辨率发生变化，请重新选择。")
    captured_at = time.monotonic()
    layers = _layers(rect)
    mask = _privacy_mask(api, layers, (rect[2] - rect[0], rect[3] - rect[1]), stop)
    bound = None
    if source.interactive:
        from .displays import catalog, present

        bound = catalog(api, source.monitor, rect, title, captured_at, layers, mask, stop)
    d._checkpoint(stop)
    try:
        image = _monitor_pixels(rect)
    except (pywintypes.error, OSError, d.DesktopError) as exc:
        # 显示器暂时不可读时重试原来源。拔出或布局改变仍须重新选择。
        if _monitor(source.monitor)[0] != expected:
            raise d.DesktopError("显示器配置已改变，请重新选择。") from exc
        raise d.FrameMoved("暂时无法读取显示器。") from exc
    d._checkpoint(stop)
    if _monitor(source.monitor)[0] != rect:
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
            from .displays import stable_regions

            bound = stable_regions(bound, mask, stable)
    # Password fields may appear without changing the HWND, title or Z order.
    # Never release a frame with a new protected region or stale control list.
    rechecked = _privacy_mask(api, after, image.size, stop)
    if ImageChops.subtract(rechecked, mask).getbbox():
        if source.interactive:
            raise d.FrameMoved("屏幕隐私区域正在变化。")
        mask = ImageChops.lighter(mask, rechecked)
    image.paste(_MASK, (0, 0, *image.size), mask)
    if bound is not None:
        snap = present(bound, image)
        return Frame(version, captured_at, False, snap.image, snap.text, snap, rect, title)
    text = json.dumps({"显示器": title, "范围": "只读，深灰遮罩区域不可见"}, ensure_ascii=False)
    return Frame(version, captured_at, False, d._jpeg(image), text, None, rect, title)


def _sample(api, source, expected, stop, version):
    if source.monitor:
        return _screen(api, source, expected, stop, version)
    snap = (
        expected.sample(api, source.vision, stop)
        if source.follow or source.peers
        else d._observe(api, source.hwnd, source.vision, expected=source, stop=stop)
    )
    return Frame(version, snap.created, False, snap.image, snap.text, snap, snap.rect, snap.title)


def _thumbnail(frame):
    if not frame.image:
        return None
    with Image.open(BytesIO(base64.b64decode(frame.image)), formats=["JPEG"]) as im:
        im.draft("RGB", (128, 72))
        return im.convert("RGB").resize((128, 72), Image.Resampling.BILINEAR)


def _different(a, b):
    if a is None or b is None:
        return a is not b
    # Ignore JPEG noise and small blinking carets, keep localized/color-only changes.
    hist = ImageChops.difference(a, b).histogram()
    return any(sum(hist[i + 19 : i + 256]) >= 20 for i in (0, 256, 512))


class Watch:
    """One source per instance. No backlog: newest sample and six recent changes."""

    def __init__(self, source: Source, on_event: Callable):
        self.source = source
        self._emit = on_event
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._latest: Frame | None = None
        self._changes: deque[Frame] = deque(maxlen=6)
        self._deadline = 0.0
        self._worker = threading.Thread(target=self._run, name="Windows observer", daemon=True)
        self._timer = threading.Thread(target=self._watchdog, name="Observer timeout", daemon=True)

    def start(self):
        with self._lock:
            if self._stop.is_set() or self._deadline:
                raise d.DesktopError("每次开始共享请重新选择目标。")
            self._deadline = time.monotonic() + _TIMEOUT
            self._worker.start()
            self._timer.start()
        return self

    def _clear(self):
        self._stop.set()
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
        with self._lock:
            f = self._latest
            return f if f and time.monotonic() - f.created < max_age else None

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
        # PrintWindow can stall inside another application. Stop publishing even
        # if the OS hasn't yet returned control of its DC to the worker.
        while not self._stop.wait(0.25):
            with self._lock:
                if time.monotonic() < self._deadline or self._stop.is_set():
                    continue
                if self.source.monitor:
                    # 保留唯一工作线程，阻塞返回前不再持有或发布失效画面。
                    self._latest = None
                    self._changes.clear()
                    self._deadline = time.monotonic() + _TIMEOUT
                    continue
                self._clear()
            self._emit("error", "画面更新超时，已停止共享。")
            return

    def _run(self):
        try:
            with d._session() as api:
                scope = _monitor(self.source.monitor)[0] if self.source.monitor else None
                if self.source.peers:
                    from .workspace import Windows

                    scope = Windows(self.source)
                elif self.source.follow:
                    from .window_tree import Family

                    scope = Family(self.source.hwnd, self.source.pid, self.source.title)
                version = 0
                baseline = None
                previous = None
                while not self._stop.is_set():
                    self._wake.clear()
                    start = time.monotonic()
                    try:
                        frame = _sample(api, self.source, scope, self._stop, version + 1)
                    except d.FrameMoved:
                        self._stop.wait(0.15 if self.source.monitor else 0.05)
                        continue
                    version += 1
                    if self._stop.is_set():
                        return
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
                    )
                    if changed:
                        baseline = thumb
                        frame = replace(frame, changed=True)
                    with self._lock:
                        if self._stop.is_set():
                            return
                        self._deadline = time.monotonic() + _TIMEOUT
                        self._expire(frame.created)
                        if changed:
                            # After a long idle period, retain the immediately preceding
                            # baseline as well as the new state for "what changed?".
                            if not self._changes and previous:
                                self._changes.append(replace(previous, changed=True))
                            self._changes.append(frame)
                        self._latest = previous = frame
                    self._emit("frame", frame)
                    self._wake.wait(max(0.0, start + _PERIOD - time.monotonic()))
        except d.DesktopError as exc:
            self._fail(str(exc))
        except Exception:
            self._fail("无法继续观察，请重新选择共享范围。")
