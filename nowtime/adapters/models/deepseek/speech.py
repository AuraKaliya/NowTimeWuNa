"""Cancelable DeepSeek TTS stream for the composed duplex path.

Each response has its own socket. No transcript, microphone data or credentials
are written to disk. Callbacks must be nonblocking (audio queue or Qt signal).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections import deque
from dataclasses import dataclass, field
from threading import RLock, Thread, current_thread
from time import monotonic

import httpx
from websockets.exceptions import InvalidStatus

from nowtime.adapters.models.live.wire import DirectConnection
from nowtime.application.conversation.turns import segments

_HOST = "api.deepseek.com/v1/tools/tts"
_NETWORK = "语音合成连接中断，请检查网络或稍后重试。"
_BUSY = "语音合成服务繁忙，请稍后重试。"
_BAD = "语音合成未返回完整的 PCM 音频。"
_LIMIT = "合成文本过长，请缩短本轮回答。"
_PCM_PER_SECOND = 24000 * 2
_PREVIEW_CAP = _PCM_PER_SECOND  # At most one second of uncommitted output.


class _Failure(Exception):
    """Only fixed local messages may reach the UI."""


def _auth():
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not re.fullmatch("[!-~]{1,4096}", key):
        raise _Failure("请检查本机 DEEPSEEK_API_KEY。")
    return {"Authorization": "Bearer " + key}


def _status(code):
    return {
        400: "语音合成内容无效或不适合朗读。",
        401: "语音合成密钥无效。",
        402: "语音合成余额不足。",
        403: "当前账户无语音合成权限。",
        429: _BUSY,
        503: _BUSY,
        504: "语音合成超时，请稍后重试。",
    }.get(code, _NETWORK)


@dataclass
class _Turn:
    pieces: deque[str] = field(default_factory=deque, repr=False)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    preparing: bool = False
    speculative: bool = False
    held: bytearray = field(default_factory=bytearray, repr=False)
    released: asyncio.Event = field(default_factory=asyncio.Event)
    finishing: bool = False
    charged: int = 0
    sent_text: bool = False
    sent_end: bool = False
    buffered_until: float = 0
    tail: bytes = field(default=b"", repr=False)
    size: int = 0


class DeepSpeaker:
    """Thread-safe response lifecycle. Stop before clearing the playback queue."""

    def __init__(self, emit, voice="stella"):
        if voice not in ("stella", "tide"):
            raise ValueError("请选择 stella 或 tide 音色。")
        self._emit = emit
        self._voice = voice
        self._lock = RLock()
        self._active = None
        self._closed = False
        self._loop = None
        self._changed = asyncio.Event()
        self._worker = Thread(target=self._run, name="DeepSeek speech", daemon=True)
        self._worker.start()

    @property
    def pending(self):
        with self._lock:
            turn = self._active
            return turn is not None and not turn.preparing and not turn.speculative

    def _schedule(self, callback):
        # Before the worker starts it will see the queued state on its first pass.
        if self._loop is not None:
            self._loop.call_soon_threadsafe(callback)

    def prepare(self):
        """Connect in parallel with tentative inference, without supplying text."""
        with self._lock:
            if not self._closed and self._active is None:
                self._active = _Turn(preparing=True)
                self._schedule(self._changed.set)

    def speculate(self) -> bool:
        """Accept tentative read-only text, withholding all events until committed."""
        with self._lock:
            if self._closed:
                return False
            turn = self._active
            if turn is None:
                self._active = _Turn(speculative=True)
                self._schedule(self._changed.set)
            elif turn.preparing:
                turn.preparing = False
                turn.speculative = True
            else:
                return False
            return True

    def commit_preview(self) -> bool:
        """Release a validated answer once. A failed preview can be replaced by begin()."""
        with self._lock:
            turn = self._active
            if turn is None or not turn.speculative:
                return False
            turn.speculative = False
            # Serialize this handoff with stop() and the next network packet. The
            # playback clock starts now, not when the tentative data was received.
            if turn.held:
                data = bytes(turn.held)
                turn.held.clear()
                turn.buffered_until = monotonic() + len(data) / _PCM_PER_SECOND
                self._emit("pcm", data)
            self._schedule(turn.released.set)
            return True

    def begin(self):
        with self._lock:
            if self._closed:
                return
            if self._active is not None and self._active.preparing:
                self._active.preparing = False
                return
            self.stop()
            self._active = _Turn()
            self._schedule(self._changed.set)

    def feed(self, text):
        with self._lock:
            turn = self._active
            if turn is None or turn.preparing or turn.finishing or not text:
                return
            if not turn.charged and not text.strip():
                return
            if len(text) > 10000:
                turn.charged = 10001
            else:
                turn.charged += len(text) + sum(
                    "\u3400" <= c <= "\u9fff" or "\U00020000" <= c <= "\U000323af" for c in text
                )
            if turn.charged > 10000:
                self.stop()
                if not turn.speculative:
                    self._emit("error", _LIMIT)
                    self._emit("done", True)
                return
            turn.pieces.append(text)
            self._schedule(turn.wake.set)

    def finish(self):
        with self._lock:
            turn = self._active
            if turn is None or turn.preparing or turn.finishing:
                return
            turn.finishing = True
            if not turn.charged:
                self.stop()
                if not turn.speculative:
                    self._emit("done", True)
            else:
                self._schedule(turn.wake.set)

    def stop(self):
        with self._lock:
            turn, self._active = self._active, None
            if turn is not None:
                turn.pieces.clear()
                turn.held.clear()
                turn.tail = b""
                if turn.task is not None:
                    self._schedule(turn.task.cancel)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self.stop()
                self._schedule(self._changed.set)

    def wait_closed(self, timeout=2):
        if current_thread() is not self._worker:
            self._worker.join(timeout)
        return not self._worker.is_alive()

    def _run(self):
        asyncio.run(self._service())

    async def _service(self):
        # Keep retiring sockets alive until their close frames are flushed. asyncio.run
        # otherwise cancels them a second time while they are in the cleanup block.
        tasks = set()
        while True:
            with self._lock:
                self._loop = asyncio.get_running_loop()
                self._changed.clear()
                if self._closed:
                    self._loop = None
                    break
                turn = self._active
                if turn is not None and turn.task is None:
                    turn.task = asyncio.create_task(self._speak(turn))
                    tasks.add(turn.task)
                    turn.task.add_done_callback(tasks.discard)
            await self._changed.wait()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _pieces(self, turn):
        while True:
            with self._lock:
                if turn is not self._active:
                    raise asyncio.CancelledError
                turn.wake.clear()
                if turn.pieces:
                    text = turn.pieces.popleft()
                elif turn.finishing:
                    return
                else:
                    text = None
            if text is None:
                await turn.wake.wait()
            else:
                yield text

    async def _speak(self, turn):
        error = None
        try:
            await self._stream(turn)
        except _Failure as exc:
            error = str(exc)
        except Exception:
            error = _NETWORK
        with self._lock:
            if turn is not self._active:
                return
            if error and (turn.preparing or turn.speculative):
                self._active = None
                turn.held.clear()
                turn.pieces.clear()
                return
            wait_commit = turn.speculative
            wait_text = error and not turn.charged
        if wait_commit:
            # The complete response may arrive before ASR is final.
            await turn.released.wait()
        elif wait_text:
            # Silent actions shouldn't surface failures of idle connections.
            await turn.wake.wait()
        with self._lock:
            if turn is self._active:
                self._active = None
                if error:
                    self._emit("error", error)
                self._emit("done", True)

    async def _stream(self, turn):
        headers = _auth()
        try:
            ws = await DirectConnection(
                f"wss://{_HOST}?voice_id={self._voice}&format=pcm",
                additional_headers=headers,
                proxy=None,
                compression=None,
                open_timeout=6,
                close_timeout=0.5,
                max_size=4 * 1024 * 1024,
                max_queue=8,
            )
        except InvalidStatus as exc:
            status = exc.response.status_code
            # Only an explicit upgrade failure is safe to retry. No text sent yet.
            if status in (405, 426, 501):
                await self._http(turn, headers)
                return
            raise _Failure(_status(status)) from None
        tx = asyncio.create_task(self._send(turn, ws))
        rx = asyncio.create_task(self._receive(turn, ws))
        try:
            await asyncio.gather(tx, rx)
        except Exception:
            # Invalidate partial audio before waiting for the WebSocket close handshake.
            with self._lock:
                if self._active is turn and turn.speculative:
                    self._active = None
                    turn.held.clear()
                    turn.pieces.clear()
            raise
        finally:
            tx.cancel()
            rx.cancel()
            await asyncio.gather(tx, rx, return_exceptions=True)
            await ws.close()

    async def _send(self, turn, ws):
        async for text in self._pieces(turn):
            turn.sent_text = True
            await asyncio.wait_for(
                ws.send(json.dumps({"event": "text", "text": text}, ensure_ascii=False)), 5
            )
        turn.sent_end = True
        await asyncio.wait_for(ws.send('{"event":"finish_text"}'), 5)

    async def _receive(self, turn, ws):
        while True:
            frame = await asyncio.wait_for(ws.recv(), 65)
            if isinstance(frame, bytes):
                if not turn.sent_text:
                    raise _Failure(_BAD)
                await self._audio(turn, frame)
                continue
            event = json.loads(frame)
            if not isinstance(event, dict) or event.get("event") != "finish":
                raise _Failure(_BAD)
            if event.get("code") != "success":
                raise _Failure(
                    {
                        "invalid_input": "合成文本无效。",
                        "content_filter": "语音合成内容未通过审核。",
                        "input_timeout": "等待合成文本超时。",
                        "service_error": _BUSY,
                    }.get(event.get("code"), _NETWORK)
                )
            if not turn.sent_end or turn.tail or not turn.size:
                raise _Failure(_BAD)
            return

    async def _audio(self, turn, frame):
        # HTTP chunks can split a sample. Emit only complete 16-bit samples.
        raw = turn.tail + frame
        end = len(raw) & ~1
        turn.tail = raw[end:]
        start = 0
        while start < end:
            with self._lock:
                if turn is not self._active:
                    raise asyncio.CancelledError
                count = min(end - start, 4800)
                if turn.speculative:
                    count = min(count, _PREVIEW_CAP - len(turn.held))
                    if count:
                        turn.held.extend(raw[start : start + count])
                        start += count
                        turn.size += count
                        continue
                    # Stop reading the bounded transport until commit or cancellation.
                    wait = None
                else:
                    now = monotonic()
                    wait = turn.buffered_until - now - 1.0
                    if wait <= 0:
                        self._emit("pcm", raw[start : start + count])
                        turn.buffered_until = max(now, turn.buffered_until) + count / _PCM_PER_SECOND
                        start += count
                        turn.size += count
                        continue
            if wait is None:
                await turn.released.wait()
            else:
                await asyncio.sleep(wait)

    async def _http(self, turn, headers):
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
            tail = ""
            async for text in self._pieces(turn):
                ready, tail = segments(tail + text, first=not turn.size)
                if ready:
                    await self._post(turn, client, headers, "".join(ready))
            if tail.strip():
                await self._post(turn, client, headers, tail)

    async def _post(self, turn, client, headers, text):
        body = {"text": text, "voice_id": self._voice, "format": "pcm"}
        before = turn.size
        async with client.stream("POST", f"https://{_HOST}", headers=headers, json=body) as response:
            if response.status_code != 200:
                raise _Failure(_status(response.status_code))
            if response.headers.get("content-type", "").split(";")[0].strip().lower() != "audio/pcm":
                raise _Failure(_BAD)
            async for data in response.aiter_bytes():
                await self._audio(turn, data)
        if turn.tail or before == turn.size:
            raise _Failure(_BAD)
