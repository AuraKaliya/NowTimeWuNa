"""Local Mandarin/English ASR, SAPI speech and lip-sync. No network audio service or recordings."""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from nowtime.adapters.audio.duplex import (
    FRAME,
    FRAME_BYTES,
    RATE,
    SILENCE,
    AudioClock,
    Duplex,
    PlaybackReference,
)
from nowtime.paths import PATHS
from nowtime.paths import MODEL_ROOT, ROOT

MODEL_NAME = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
EventSink = Callable[[str, object], None]


def model_path() -> Path:
    """依次查找指定的完整模型目录、随项目交付的模型和本机安装目录。"""
    override = os.environ.get("NOWTIME_ASR_MODEL")
    if override and not PATHS.installed:
        return Path(override).expanduser()
    local = ROOT / "assets" / MODEL_NAME
    return local if local.is_dir() else MODEL_ROOT / "SherpaOnnx" / MODEL_NAME


def _load_model():
    import sherpa_onnx

    base = model_path()
    files = {
        "tokens": base / "tokens.txt",
        "encoder": base / "encoder-epoch-99-avg-1.int8.onnx",
        "decoder": base / "decoder-epoch-99-avg-1.onnx",
        "joiner": base / "joiner-epoch-99-avg-1.int8.onnx",
    }
    if not all(path.is_file() for path in files.values()):
        raise FileNotFoundError("未找到中英识别模型，请运行 tools\\install_voice.ps1")
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        **{name: str(path) for name, path in files.items()},
        num_threads=2,
        enable_endpoint_detection=True,
        rule2_min_trailing_silence=0.85,
        rule3_min_utterance_length=40,
        decoding_method="modified_beam_search",
    )


class _Decoder:
    """One online stream per input session, including playback and double-talk."""

    def __init__(self, model, rate: int):
        self._model = model
        self._rate = rate
        self.reset()

    def reset(self):
        self._stream = self._model.create_stream()
        self._previous = ""

    def feed(self, block: bytes) -> tuple[str, str] | None:
        import numpy as np

        m, s = self._model, self._stream
        s.accept_waveform(self._rate, np.frombuffer(block, dtype=np.int16).astype(np.float32) / 32768)
        if not m.is_ready(s):
            return None
        while m.is_ready(s):
            m.decode_stream(s)
        text = m.get_result(s).strip()
        if m.is_endpoint(s):
            m.reset(s)
            self._previous = ""
            return ("final", text) if text else None
        if text and text != self._previous:
            self._previous = text
            return "partial", text
        return None


def _mouth_level(block: bytes) -> float:
    samples = memoryview(block).cast("h")
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return min(1.0, max(0.0, (rms - 60) / 3600))


class _Narrator:
    """Keep all COM objects on one worker, including their destruction."""

    def __init__(self):
        from win32com.client.dynamic import Dispatch

        self._dispatch = Dispatch
        self._voice = Dispatch("SAPI.SpVoice")
        tokens = self._voice.GetVoices("Language=804")
        if not tokens.Count:
            raise RuntimeError("请先安装 Windows 简体中文语音包（普通话）")
        self._voice.Voice = tokens.Item(0)
        self._voice.Rate = 1

    def render(self, text: str) -> bytes:
        # Render to memory, never give the TTS engine the default speaker.
        stream = self._dispatch("SAPI.SpMemoryStream")
        fmt = self._dispatch("SAPI.SpAudioFormat")
        fmt.Type = 18  # SAFT16kHz16BitMono. Match capture, AEC and ASR.
        stream.Format = fmt
        self._voice.AllowAudioOutputFormatChangesOnNextSet = False
        self._voice.AudioOutputStream = stream
        # 部分 Windows 语音引擎拒绝空请求。保持已配置的内存输出，不向设备发声。
        if not text.strip():
            return b""
        self._voice.Speak(text, 16)  # SVSFIsNotXML. Never interpret model text as SSML.
        return bytes(stream.GetData())


def _play(pcm: bytes, cancelled: threading.Event, emit: EventSink, reference: PlaybackReference):
    import sounddevice as sd

    if not pcm or cancelled.is_set():
        return
    clock = AudioClock(output=True)
    finished = threading.Event()
    levels = deque(maxlen=1)
    cursor = 0

    def render(out, frames, timing, status):
        nonlocal cursor
        if cancelled.is_set():
            out[:] = SILENCE
            return
        block = pcm[cursor : cursor + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
        out[:] = block
        reference.push(clock.stamp(timing, frames), block)
        levels.append(block)
        cursor += FRAME_BYTES
        if cursor >= len(pcm):
            raise sd.CallbackStop

    with sd.RawOutputStream(
        channels=1,
        dtype="int16",
        samplerate=RATE,
        blocksize=FRAME,
        latency="low",
        callback=render,
        finished_callback=finished.set,
    ) as out:
        deadline = time.monotonic() + len(pcm) / (RATE * 2) + 3
        last_level = 0.0
        while not finished.wait(0.01):
            if cancelled.is_set():
                out.abort()
                break
            if time.monotonic() > deadline:
                out.abort()
                raise RuntimeError("扬声器无响应，请检查默认输出设备")
            if levels and time.monotonic() - last_level >= 0.025:
                emit("level", _mouth_level(levels.pop()))
                last_level = time.monotonic()


class Voice:
    """Non-blocking facade. The event sink must marshal worker events to the UI."""

    def __init__(self, on_event: EventSink):
        self._notify = on_event
        self._cv = threading.Condition()
        self._closed = False
        self._capture: threading.Event | None = None
        self._stop = threading.Event()
        self._active: threading.Event | None = None
        self._pending: deque[str] = deque()
        self._headphones = False
        self._reference = PlaybackReference()
        self._workers = [
            threading.Thread(target=self._input_loop, daemon=True, name="voice-in"),
            threading.Thread(target=self._output_loop, daemon=True, name="voice-out"),
        ]
        for worker in self._workers:
            worker.start()

    def _emit(self, kind: str, value: object):
        if not self._closed:
            self._notify(kind, value)

    @property
    def pending(self) -> bool:
        """Include time in synthesis, before the first playable sound exists."""
        with self._cv:
            return self._active is not None or bool(self._pending)

    @property
    def capturing(self) -> bool:
        """The latest input request, including device startup. False on failure."""
        with self._cv:
            return self._capture is not None

    def _input_event(self, session, kind, value):
        # A device may close while the decoder is returning its last result.
        with self._cv:
            if self._capture is session:
                self._emit(kind, value)

    def set_barge_in(self, enabled: bool):
        """Headphones bypass echo cancellation. Both modes listen while speaking."""
        self._headphones = bool(enabled)

    def listen(self, enabled: bool):
        with self._cv:
            if self._closed or bool(self._capture) == bool(enabled):
                return
            if self._capture:
                self._capture.set()
            self._capture = threading.Event() if enabled else None
            self._cv.notify_all()

    def say(self, text: str):
        text = text.strip()
        if text:
            with self._cv:
                if not self._closed:
                    # Bound synthesis time even for replies without punctuation.
                    self._pending.extend(text[i : i + 100] for i in range(0, len(text), 100))
                    self._cv.notify_all()

    def stop(self):
        with self._cv:
            self._stop.set()
            self._active = None
            self._pending.clear()
            self._stop = threading.Event()

    def close(self):
        with self._cv:
            self.listen(False)
            self.stop()
            self._closed = True
            self._cv.notify_all()

    def wait_closed(self, timeout: float = 2.0) -> bool:
        """After close(), let native streams unwind before interpreter teardown."""
        deadline = time.monotonic() + timeout
        for worker in self._workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        return all(not worker.is_alive() for worker in self._workers)

    def _input_loop(self):
        model = None
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._capture is not None or self._closed)
                if self._closed:
                    return
                session = self._capture
            error = None
            try:
                if model is None:
                    self._input_event(session, "status", "加载本地中英识别模型…")
                    model = _load_model()
                if not session.is_set():
                    self._record(model, session)
            except Exception as exc:
                error = f"语音输入不可用，{exc}"
            finally:
                with self._cv:
                    if self._capture is session:
                        self._capture = None
                        if error:
                            self._emit("error", error)
                    if self._capture is None:
                        self._emit("listening", False)

    def _record(self, model, session: threading.Event):
        import sounddevice as sd

        decoder = _Decoder(model, RATE)
        processor = Duplex()
        clock = AudioClock(output=False)
        # Never block PortAudio on inference. Drop oldest blocks on major stalls.
        blocks = deque(maxlen=60)
        ready = threading.Event()

        def callback(data, frames, timing, status):
            blocks.append((clock.stamp(timing, frames), bytes(data)))
            ready.set()

        with sd.RawInputStream(
            samplerate=RATE,
            channels=1,
            blocksize=FRAME,
            dtype="int16",
            latency="low",
            callback=callback,
        ) as source:
            self._input_event(session, "listening", True)
            while not session.is_set():
                if not blocks:
                    if not ready.wait(0.1) and not source.active:
                        raise RuntimeError("麦克风连接中断，请检查系统默认输入设备")
                    ready.clear()
                    continue
                stamp, block = blocks.popleft()
                for offset in range(0, len(block), FRAME_BYTES):
                    microphone = block[offset : offset + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
                    render = self._reference.take(stamp + offset / (2 * RATE))
                    clean, event = processor.process(microphone, render, self._headphones)
                    if event:
                        self._input_event(session, event, True)
                    result = decoder.feed(clean)
                    if result:
                        self._input_event(session, *result)

    def _output_loop(self):
        apartment = narrator = None
        try:
            while True:
                with self._cv:
                    self._cv.wait_for(lambda: self._pending or self._closed)
                    if self._closed:
                        return
                    text = self._pending.popleft()
                    cancelled = self._active = self._stop
                playing = False
                error = None
                try:
                    # Retry on the next request if COM or the device is unavailable.
                    if apartment is None:
                        import pythoncom

                        pythoncom.CoInitialize()
                        apartment = pythoncom
                    if narrator is None:
                        narrator = _Narrator()
                    if cancelled.is_set():
                        continue
                    pcm = narrator.render(text)
                    with self._cv:
                        if cancelled.is_set():
                            continue
                        playing = True
                        self._emit("speaking", True)
                    _play(pcm, cancelled, self._emit, self._reference)
                except Exception as exc:
                    narrator = None
                    error = f"朗读不可用，{exc}"
                finally:
                    with self._cv:
                        if self._active is cancelled:
                            self._active = None
                            if error:
                                self._pending.clear()
                                self._emit("error", error)
                        if playing:
                            self._emit("level", 0.0)
                            self._emit("speaking", False)
        finally:
            narrator = None
            if apartment is not None:
                apartment.CoUninitialize()
