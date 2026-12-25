"""Direct capture or duplex PCM session. No ASR, speech synthesis or network calls."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext
from time import monotonic

import numpy as np

from nowtime.adapters.audio.duplex import (
    FRAME,
    FRAME_BYTES,
    RATE,
    SILENCE,
    AudioClock,
    Duplex,
    PlaybackReference,
)
from nowtime.adapters.audio.voice import EventSink, _mouth_level

AudioObserver = Callable[[bytes, bytes], None]

OUT_RATE = 24_000
OUT_FRAME = OUT_RATE // 100
OUT_BYTES = OUT_FRAME * 2
ZERO = bytes(OUT_BYTES)
_MAX_BYTES = OUT_RATE * 2 * 16
_PREFILL = OUT_BYTES * 3
_OVERLAP_LEAD = OUT_BYTES * 25
_CROSSFADE = np.linspace(0.0, 1.0, OUT_FRAME)

# Each step is a 10 ms callback. Ramp down in two blocks and back up in six;
# precompute the sample gains so a reversal always starts at the current gain.
_DUCK_STEPS = 6
_GAINS = np.linspace(1.0, 0.30, _DUCK_STEPS + 1)
_ENVELOPES = np.linspace(_GAINS[:, None], _GAINS[None, :], OUT_FRAME, axis=-1)


class _Downsample:
    """24 to 16 kHz on the AEC reference only. Keep filter state across callbacks."""

    def __init__(self):
        # Interpolate by two, low-pass at 7.2 kHz on the 48 kHz grid, decimate by three.
        taps = np.sinc(0.3 * np.arange(-30, 31)) * np.hamming(61)
        self.taps = taps * (2.0 / taps.sum())
        self.buffer = np.zeros(60 + OUT_FRAME * 2)

    def process(self, block: bytes) -> bytes:
        self.buffer[60::2] = np.frombuffer(block, dtype="<i2")
        signal = np.convolve(self.buffer, self.taps, mode="valid")[::3]
        self.buffer[:60] = self.buffer[-60:]
        return signal.round().clip(-32768, 32767).astype("<i2").tobytes()


class NativeAudio:
    """Model input is unsegmented 16 kHz mono s16le. Model output is 24 kHz mono s16le.

    emit(kind, value) runs on the audio worker and must not block. A detected
    onset flushes turn-based speech. Continuous peers keep playing through VAD.
    Adaptive sessions delegate the onset decision to their owner, retaining all samples.
    An optional local observer sees one (raw mic, aligned playback) pair per captured
    10 ms block, both mono 16 kHz s16le. It must enqueue immediately without blocking.
    In input_only mode the playback reference is silence for the whole session.
    The session owner must discard superseded model chunks still in transit.
    """

    def __init__(
        self,
        emit: EventSink,
        headphones=False,
        overlap=False,
        *,
        adaptive=False,
        observer: AudioObserver | None = None,
        input_only=False,
    ):
        if adaptive and overlap:
            raise ValueError("连续模型和本地语音重叠策略不能同时启用。")
        if input_only and overlap:
            raise ValueError("仅收音模式不能启用连续播放。")
        self._input_only = input_only
        self._observer = observer
        self._adaptive = adaptive and not input_only
        self._ducked = False
        self._duck_step = 0
        self._scaled = np.empty(OUT_FRAME, dtype="<i2") if self._adaptive else None
        self._emit = emit
        self._headphones = headphones
        self._overlap = overlap
        self._voice_until = 0.0
        self._closed = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="native-pcm", daemon=True)
        self._started = False
        self._muted = input_only
        self._fault = ""
        self._adc = AudioClock(False)
        self._dac = None if input_only else AudioClock(True)
        self._input = deque(maxlen=50)
        self._rendered = deque(maxlen=100)
        self._queue = bytearray()
        self._cursor = 0
        self._epoch = 0
        self._prime_until = 0.0
        self._audible_until = 0.0

    def start(self):
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("语音会话已结束。")
            if not self._started:
                self._started = True
                self._thread.start()

    @property
    def pending(self):
        with self._lock:
            if self._overlap:
                # A duplex model can stream silence for the entire connection.
                return not self._closed.is_set() and monotonic() < self._voice_until
            return not self._closed.is_set() and (
                len(self._queue) - self._cursor >= 2 or monotonic() < self._audible_until
            )

    def set_muted(self, muted: bool):
        with self._lock:
            self._muted = self._input_only or bool(muted)
            if self._muted:
                self._flush()

    def duck(self, enabled: bool):
        """Change only this session's output level. The input and PCM queue remain live."""
        with self._lock:
            if self._adaptive and not (self._closed.is_set() or self._muted or self._fault):
                self._ducked = bool(enabled)
                # If the next syllable has not arrived yet, it can start at target gain.
                if self._cursor == len(self._queue) and monotonic() >= self._audible_until:
                    self._duck_step = _DUCK_STEPS if self._ducked else 0

    def _scale(self, block: bytes) -> bytes:
        step = self._duck_step
        target = min(_DUCK_STEPS, step + 3) if self._ducked else max(0, step - 1)
        self._duck_step = target
        samples = np.frombuffer(block, dtype="<i2")
        # Gain is bounded by 1.0 and the scratch array is private to this output stream.
        np.multiply(samples, _ENVELOPES[step, target], out=self._scaled, casting="unsafe")
        return self._scaled.tobytes()

    def _flush(self):
        self._ducked = False
        self._duck_step = 0
        self._epoch += 1
        self._queue.clear()
        self._cursor = 0
        self._prime_until = self._audible_until = self._voice_until = 0.0
        self._ready.set()

    def stop_playback(self):
        with self._lock:
            self._flush()

    def _interrupt(self):
        if self._adaptive:
            # Never trim TTS here. The owner can duck, resume, or flush immediately.
            return
        if not self._overlap:
            self.stop_playback()
            return
        with self._lock:
            # A continuous peer hears interjections and can finish or yield
            # naturally. A short overlap isn't a command to cut the audio.
            latest = (len(self._queue) & ~1) - _OVERLAP_LEAD
            if latest <= self._cursor:
                return
            # Cross-fade one 10 ms block into the live edge if the server ran ahead.
            prev = np.frombuffer(self._queue, dtype="<i2", count=OUT_FRAME, offset=self._cursor)
            new = np.frombuffer(self._queue, dtype="<i2", count=OUT_FRAME, offset=latest)
            blend = prev * (1 - _CROSSFADE) + new * _CROSSFADE
            self._queue[latest : latest + OUT_BYTES] = blend.round().astype("<i2").tobytes()
            del prev, new
            self._cursor = latest

    def _skip_leading_silence(self):
        # Remove excess silence, never syllables, when a continuous stream runs ahead.
        excess = len(self._queue) - self._cursor - _OVERLAP_LEAD
        frames = excess // OUT_BYTES
        if frames > 0:
            samples = np.frombuffer(
                self._queue, dtype="<i2", count=frames * OUT_FRAME, offset=self._cursor
            )
            peaks = np.flatnonzero((samples > 96) | (samples < -96))
            quiet = int(peaks[0]) // OUT_FRAME if len(peaks) else frames
            self._cursor += quiet * OUT_BYTES

    def play(self, pcm24: bytes):
        if not pcm24:
            return
        with self._lock:
            if self._closed.is_set() or self._muted or self._fault:
                return
            waiting = len(self._queue) - self._cursor
            if waiting + len(pcm24) > _MAX_BYTES:
                self._fault = "实时语音积压过长，已停止播放，请重新连接。"
                self._flush()
                return
            # Compact on the producer, never copy the entire queue in PortAudio.
            if self._cursor >= OUT_RATE * 2:
                del self._queue[: self._cursor]
                self._cursor = 0
            now = monotonic()
            if not waiting and now >= self._audible_until:
                self._prime_until = now + 0.030
            self._queue.extend(pcm24)
            if self._overlap:
                self._skip_leading_silence()

    def close(self):
        self._closed.set()
        self.stop_playback()

    def wait_closed(self, timeout=2.0):
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def _capture(self, data, frames, timing, status):
        if self._closed.is_set():
            return
        if (
            frames != FRAME
            or len(self._input) >= self._input.maxlen
            or getattr(status, "input_overflow", False)
        ):
            self._fault = "麦克风数据不连续，已停止实时语音，请检查设备和系统负载。"
        else:
            self._input.append((self._adc.stamp(timing, frames), bytes(data)))
        self._ready.set()

    def _render(self, out, frames, timing, status):
        if frames != OUT_FRAME:
            out[:] = bytes(2 * frames)
            self._fault = "扬声器缓冲大小发生变化，请重新连接。"
            self._ready.set()
            return
        # AudioClock's units are 16 kHz samples. Both streams have a 10 ms cadence.
        stamp = self._dac.stamp(timing, FRAME)
        with self._lock:
            epoch = self._epoch
            waiting = len(self._queue) - self._cursor
            active = waiting >= 2 and (waiting >= _PREFILL or monotonic() >= self._prime_until)
            if active and not self._closed.is_set() and not self._fault:
                take = min(OUT_BYTES, waiting - waiting % 2)
                block = bytes(self._queue[self._cursor : self._cursor + take]).ljust(OUT_BYTES, b"\0")
                if self._ducked or self._duck_step:
                    block = self._scale(block)
                self._cursor += take
                self._prime_until = 0.0
                self._audible_until = max(stamp, monotonic()) + 0.060
            else:
                block = ZERO
                active = False
            # Both mouth animation and AEC must see the samples actually rendered.
            out[:] = block
            self._rendered.append((stamp, block, epoch, active))

    def _process(self, mic, speaker):
        duplex = Duplex()
        reference = PlaybackReference() if speaker is not None else None
        convert = _Downsample() if speaker is not None else None
        speaking = False
        last_level = 0.0
        packet = bytearray()
        last_mic = last_out = monotonic()
        while not self._closed.is_set():
            self._ready.wait(0.05)
            self._ready.clear()
            if self._closed.is_set():
                break
            if self._fault:
                raise RuntimeError
            while speaker is not None and self._rendered:
                stamp, raw, epoch, active = self._rendered.popleft()
                # Previously submitted samples may still echo after a local interruption.
                reference.push(stamp, convert.process(raw))
                last_out = monotonic()
                if active and epoch == self._epoch:
                    level = _mouth_level(raw)
                    if self._overlap:
                        if not level:
                            continue
                        with self._lock:
                            if self._epoch != epoch:
                                continue
                            self._voice_until = max(stamp, last_out) + 0.080
                    if not speaking:
                        self._emit("speaking", True)
                        speaking = True
                        last_level = 0.0
                    if last_out - last_level >= 0.025:
                        self._emit("level", level)
                        last_level = last_out
            while self._input and not self._closed.is_set() and not self._fault:
                stamp, raw = self._input.popleft()
                last_mic = monotonic()
                playback = reference.take(stamp) if reference is not None else SILENCE
                if self._observer is not None:
                    self._observer(raw, playback)
                clean, edge = duplex.process(raw, playback, self._headphones)
                if edge == "onset" and speaker is not None:
                    self._interrupt()
                if edge:
                    self._emit(edge, True)
                packet.extend(clean)
                if len(packet) == FRAME_BYTES * 2 and not self._closed.is_set():
                    self._emit("pcm", bytes(packet))
                    packet.clear()
            if speaking and not self.pending:
                self._emit("level", 0.0)
                self._emit("speaking", False)
                speaking = False
            now = monotonic()
            if not mic.active or now - last_mic > 1.5:
                self._fault = "麦克风已断开或停止响应，请检查系统默认输入设备。"
                raise RuntimeError
            if speaker is not None and (not speaker.active or now - last_out > 1.5):
                self._fault = "扬声器已断开或停止响应，请检查系统默认输出设备。"
                raise RuntimeError

    def _run(self):
        try:
            import sounddevice as sd

            opts = dict(channels=1, dtype="int16", latency="low")
            output = (
                nullcontext()
                if self._input_only
                else sd.RawOutputStream(
                    samplerate=OUT_RATE, blocksize=OUT_FRAME, callback=self._render, **opts
                )
            )
            with output as speaker:
                if self._closed.is_set():
                    return
                with sd.RawInputStream(
                    samplerate=RATE, blocksize=FRAME, callback=self._capture, **opts
                ) as mic:
                    if self._closed.is_set():
                        return
                    self._emit("listening", True)
                    self._process(mic, speaker)
        except Exception:
            if not self._closed.is_set():
                self._emit(
                    "error", self._fault or "实时音频不可用，请检查麦克风权限和系统默认音频设备。"
                )
        finally:
            self.close()
            self._input.clear()
            self._rendered.clear()
            self._emit("level", 0.0)
            self._emit("speaking", False)
            self._emit("listening", False)
