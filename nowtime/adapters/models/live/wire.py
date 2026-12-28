"""One bounded, cancellable WebSocket for both media directions and async tools."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from contextlib import suppress
from threading import Event, Lock, Thread
from time import monotonic

import websockets

from nowtime.adapters.models.live.protocol import LiveError, video_image


class DirectConnection(websockets.connect):
    def process_redirect(self, exc):
        # A new host must never inherit the API key or the selected video feed.
        return exc


def connect(engine):
    url, headers = engine.connection()
    return DirectConnection(
        url,
        additional_headers=headers,
        proxy=None,
        compression=None,
        max_size=4 * 1024 * 1024,
        max_queue=10,
        open_timeout=8,
        close_timeout=1,
        ping_interval=15,
        ping_timeout=12,
    )


def diagnostic(exc):
    if isinstance(exc, LiveError):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "实时服务连接或传输超时，请检查网络。"
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in (401, 403):
        return "实时服务拒绝认证，请检查密钥、区域和模型权限。"
    if status == 429:
        return "已达到实时服务并发或配额限制。"
    if isinstance(exc, websockets.ConnectionClosed):
        return "实时连接已断开。请检查服务时长限制、模型配置和网络。"
    return "无法连接原生音视频，请检查网络、地区及实时服务权限。"


async def _write(ws, packets):
    for packet in packets:
        data = json.dumps(packet, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        await asyncio.wait_for(ws.send(data), 2)


def _decode(raw):
    packet = json.loads(raw)
    if not isinstance(packet, dict):
        raise LiveError("实时协议数据格式不符。")
    return packet


class Wire:
    """Caller threads only append bounded media or control messages. Codec state is loop-local."""

    def __init__(self, engine, instructions, tools, latest, emit, *, probe=False):
        self.engine = engine
        self.codec = engine.protocol(instructions, tools)
        self.latest = latest
        self.emit = emit
        self.probe = probe
        self.closed = Event()
        self.ready = Event()
        self._lock = Lock()
        self._audio = deque(maxlen=20)
        self._commands = deque()
        self._worker = Thread(target=self._run, name="Live audiovisual transport", daemon=True)
        self.frames = self.mic_bytes = 0
        self._encoding = None
        self._frame_start = 0.0
        self._frame_continuity = 0
        self._next_frame = 0.0
        self._fault = None

    def start(self):
        self._worker.start()

    def close(self):
        self.closed.set()
        self.ready.clear()
        with self._lock:
            self._audio.clear()
            self._commands.clear()

    def wait_closed(self, timeout=3):
        if self._worker.is_alive():
            self._worker.join(timeout)
        return not self._worker.is_alive()

    def pcm(self, block):
        if not self.ready.is_set() or self.closed.is_set():
            return
        with self._lock:
            if not self.closed.is_set():
                if len(self._audio) == self._audio.maxlen:
                    self._fault = "音频发送积压，已停止共享。"
                    return
                self._audio.append((monotonic(), block))

    def command(self, kind, *args):
        if self.closed.is_set() or not self.ready.is_set():
            return False
        with self._lock:
            if len(self._commands) >= 40:
                self._fault = "实时控制队列拥塞，已停止共享。"
                return False
            if kind == "interrupt":
                self._commands = deque(x for x in self._commands if x[0] != "text")
            self._commands.append((kind, args))
        return True

    def _run(self):
        try:
            asyncio.run(self.run())
        except Exception as exc:
            if not self.closed.is_set():
                self.emit("error", diagnostic(exc))
        finally:
            self.close()
            if self.engine.access:
                self.engine.access.clear()

    async def run(self):
        work = asyncio.create_task(self._session())
        try:
            while not work.done() and not self.closed.is_set():
                await asyncio.sleep(0.02)
            if not work.done():
                await asyncio.wait({work}, timeout=1.3 if self.ready.is_set() else 0.95)
            if work.done():
                await work
        finally:
            if not work.done():
                work.cancel()
                with suppress(asyncio.CancelledError):
                    await work

    async def _session(self):
        if self.closed.is_set():
            return
        async with connect(self.engine) as ws:
            if self.closed.is_set():
                return
            await _write(ws, self.codec.setup())
            await self._duplex(ws)

    async def _duplex(self, ws):
        self._next_frame = 0
        active = False
        receive = asyncio.create_task(ws.recv())
        try:
            start = monotonic()
            while not self.closed.is_set():
                if self._fault:
                    raise LiveError(self._fault)
                if not active and monotonic() - start > 12:
                    raise LiveError("模型未确认会话已就绪，请检查接口和权限。")
                if receive.done():
                    raw = receive.result()
                    for kind, value in self.codec.receive(_decode(raw)):
                        if self.closed.is_set():
                            return False
                        if kind == "send":
                            await _write(ws, [value])
                        elif kind == "error":
                            raise LiveError(value)
                        elif kind == "ready" and not active:
                            active = True
                            self.ready.set()
                            self.emit("ready", True)
                            if self.probe:
                                return False
                        elif active:
                            self.emit(kind, value)
                    receive = asyncio.create_task(ws.recv())
                if active and not self.closed.is_set():
                    await self._outgoing(ws)
                await asyncio.wait({receive}, timeout=0.008 if active else 0.05)
        finally:
            receive.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await receive
            if self._encoding is not None:
                self._encoding.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await self._encoding
                self._encoding = None

    async def _outgoing(self, ws):
        now = monotonic()
        with self._lock:
            commands = list(self._commands)
            self._commands.clear()
            chunks = []
            while self._audio and len(chunks) < 5:
                at, block = self._audio.popleft()
                if now - at >= 0.40:
                    raise LiveError("实时输入超时，未继续发送不完整的指令。")
                chunks.append(block)
        for kind, args in commands:
            if self.closed.is_set():
                return
            if kind in ("interrupt", "result", "text"):
                await _write(ws, getattr(self.codec, kind)(*args))
        if self.closed.is_set():
            return
        data = b"".join(chunks)
        if data:
            await _write(ws, self.codec.audio(data))
            self.mic_bytes += len(data)
        if not data or now < self._next_frame or self.closed.is_set():
            return
        if self._encoding is None:
            frame = self.latest(max_age=1.4)
            if not frame or not frame.image or self.closed.is_set():
                self._next_frame = now + 0.05
                return
            self._frame_start = frame.created
            self._frame_continuity = getattr(frame, "continuity", 0)
            self._encoding = asyncio.create_task(asyncio.to_thread(video_image, frame.image))
            return
        if not self._encoding.done():
            return
        jpeg = self._encoding.result()
        self._encoding = None
        if (
            self.closed.is_set()
            or monotonic() - self._frame_start > 1.5
            or (latest := self.latest(max_age=1.5)) is None
            or getattr(latest, "continuity", 0) != self._frame_continuity
        ):
            return
        packets = self.codec.video(jpeg)
        if packets:
            await _write(ws, packets)
            self._next_frame = monotonic() + 1.01
            self.frames += 1


def probe(engine, stop, *, timeout=16):
    """Check model setup only. No audio, window, tools or API response body."""
    ready = Event()
    errors = []

    def notify(kind, value):
        if kind == "ready":
            ready.set()
        if kind == "error":
            errors.append(value)

    socket = Wire(engine, "Do not speak.", [], None, notify, probe=True)
    socket.start()
    end = monotonic() + timeout
    try:
        while not socket.closed.wait(0.05) and not stop.is_set() and monotonic() < end:
            pass
        if errors:
            raise LiveError(errors[0])
        if not ready.is_set():
            raise LiveError("连接测试未完成。")
    finally:
        socket.close()
        socket.wait_closed()
