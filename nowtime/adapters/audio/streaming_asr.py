"""Streaming local speech recognition with optional 24 kHz reply playback."""

from __future__ import annotations

import threading
from collections import deque
from time import monotonic

from nowtime.adapters.audio import voice
from nowtime.adapters.audio.duplex import RATE
from nowtime.adapters.audio.pcm import AudioObserver, NativeAudio

# At 20 ms per packet, never decode more than 600 ms behind the speaker.
_LIMIT = 30
_MAX_AGE = _LIMIT * 0.020
_LAG = "本地语音识别积压，已停止收音。请降低系统负载后重试。"


class DeepAudio:
    """One session. The device worker never runs inference or waits for a transcript.

    emit runs on the calling worker, so it must enqueue UI work without blocking.
    Only recognized text and device events reach emit. A separate optional local
    observer receives aligned microphone and playback samples without any network I/O.
    input_only sessions never open a speaker, even if the user toggles mute.
    """

    def __init__(
        self,
        emit: voice.EventSink,
        headphones=False,
        *,
        adaptive=False,
        observer: AudioObserver | None = None,
        input_only=False,
    ):
        self._emit = emit
        self._io = NativeAudio(
            self._device,
            headphones=headphones,
            adaptive=adaptive,
            observer=observer,
            input_only=input_only,
        )
        self._cv = threading.Condition()
        self._closed = False
        self._started = False
        self._listening = False
        self._generation = 0
        self._queue: deque[tuple[int, float, bytes]] = deque()
        self._worker = threading.Thread(target=self._run, name="deep-local-asr", daemon=True)

    def start(self):
        with self._cv:
            if self._closed:
                raise RuntimeError("语音会话已结束。")
            if not self._started:
                self._started = True
                self._worker.start()

    def _device(self, kind, value):
        with self._cv:
            if self._closed:
                return
            if kind == "pcm":
                if len(self._queue) >= _LIMIT:
                    # Don't splice discontinuous speech into a possible desktop command.
                    self._finish(_LAG)
                    return
                self._queue.append((self._generation, monotonic(), value))
                self._cv.notify()
                return
            if kind == "error":
                self._finish(str(value))
                return
            if kind == "listening":
                if not value:
                    self._finish("音频设备意外停止，请检查连接后重试。")
                    return
                self._listening = True
            if kind == "onset":
                # Notify the owner before recognition completes. In adaptive mode it
                # must decide whether to duck or stop, and cancel stale actions now.
                self._generation += 1
            self._emit(kind, value)

    def _run(self):
        try:
            decoder = voice._Decoder(voice._load_model(), RATE)
            with self._cv:
                if self._closed:
                    return
                self._io.start()
            while True:
                with self._cv:
                    self._cv.wait_for(lambda: self._queue or self._closed)
                    if self._closed:
                        return
                    generation, timestamp, packet = self._queue.popleft()
                if monotonic() - timestamp > _MAX_AGE:
                    self._finish(_LAG)
                    return
                result = decoder.feed(packet)
                del packet
                with self._cv:
                    if self._closed:
                        return
                    if monotonic() - timestamp > _MAX_AGE:
                        self._finish(_LAG)
                        return
                    if result and generation == self._generation:
                        self._emit(*result)
        except Exception:
            self._finish("本地语音识别不可用，请检查识别模型及运行环境，必要时运行 Setup.ps1。")

    def play(self, pcm24: bytes):
        self._io.play(pcm24)

    def duck(self, enabled: bool):
        self._io.duck(enabled)

    def stop_playback(self):
        self._io.stop_playback()

    def set_muted(self, muted: bool):
        self._io.set_muted(muted)

    @property
    def pending(self):
        return self._io.pending

    def _finish(self, error=None):
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._queue.clear()
            self._cv.notify_all()
            self._io.close()
            if error:
                self._emit("error", error)
            if self._listening:
                self._listening = False
                self._emit("level", 0.0)
                self._emit("speaking", False)
                self._emit("listening", False)

    def close(self):
        self._finish()

    def wait_closed(self, timeout=2.0):
        deadline = monotonic() + timeout
        if self._worker.is_alive() and self._worker is not threading.current_thread():
            self._worker.join(max(0.0, deadline - monotonic()))
        finished = self._io.wait_closed(max(0.0, deadline - monotonic()))
        return finished and not self._worker.is_alive()
