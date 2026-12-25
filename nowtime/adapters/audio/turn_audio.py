"""Local 16 kHz microphone / playback turn detector. No transport or disk recording."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic

import numpy as np

from nowtime.paths import MODEL_ROOT

BASE = MODEL_ROOT / "DuplexTurn" / "Nano-2.1"
_HASHES = {
    "eou": "c0d57d7ed227ec49001a395ed6bf7702d363c32004f94464c723d950fd54917b",
    "duplex": "ab9b882beb4b1fce0a4a36c80783295e33a72e7589044614bac21c92d415bdd8",
}


@dataclass(frozen=True)
class Cue:
    when: float
    action: str
    complete: float
    acknowledgment: float
    interrupt: float
    ms: float
    paired: bool


def load_detector():
    # Require local files explicitly. Never pass an unresolved HF identifier to the SDK.
    for name, expected in _HASHES.items():
        with (BASE / f"duplexturn_nano_v21_{name}_int8.onnx").open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("DuplexTurn 校验失败")
    import duplexturn

    model = duplexturn.load_nano_onnx(str(BASE), num_threads=2)
    if model.tick_ms != 40:
        raise ValueError("DuplexTurn 版本不匹配")
    return duplexturn.StreamingTurnDetector(model)


class Analyzer:
    def __init__(self):
        self.net = load_detector()
        self.tail = 0

    def tick(self, stamp, near, far):
        user = np.frombuffer(near, dtype="<i2").astype(np.float32) / 32768.0
        agent = np.frombuffer(far, dtype="<i2").astype(np.float32) / 32768.0
        self.tail = 6 if np.max(np.abs(agent)) > 0.003 else max(0, self.tail - 1)
        paired = bool(self.tail)
        if self.net.agent_speaking != paired:
            self.net.reset_turn(agent_speaking=paired)
        self.net.push_audio(user, agent if paired else None)
        result = self.net.tick()
        return Cue(
            stamp,
            result.action,
            result.p_complete,
            result.p_backchannel,
            result.p_true_interrupt,
            result.latency_ms,
            paired,
        )


class TurnAudio:
    """Background observer. Each tick is four device blocks; stale data never stops playback."""

    def __init__(self, notify):
        self.notify = notify
        self.closed = Event()
        self.ready = Event()
        self._queue = Queue(maxsize=24)
        self._worker = Thread(target=self._run, daemon=True, name="NowTime local duplex detector")
        self._seq = 0
        self.ticks = self.paired = self.dropped = 0
        self.compute_ms = 0.0
        self.last = None

    def start(self):
        self._worker.start()

    def __call__(self, near, far):
        if self.ready.is_set() and not self.closed.is_set():
            self._seq += 1
            try:
                self._queue.put_nowait((self._seq, monotonic(), near, far))
            except Full:
                self.dropped += 1

    def _run(self):
        try:
            engine = Analyzer()
            near = bytearray()
            far = bytearray()
            last = 0
            self.ready.set()
            while not self.closed.is_set():
                try:
                    seq, stamp, mic, reference = self._queue.get(timeout=0.1)
                except Empty:
                    continue
                if monotonic() - stamp > 0.20:
                    self.dropped += 1
                    continue
                if seq != last + 1:
                    engine.net.reset_turn()
                    engine.tail = 0
                    near.clear()
                    far.clear()
                last = seq
                near.extend(mic)
                far.extend(reference)
                if len(near) < 1280:
                    continue
                signal = engine.tick(stamp, near, far)
                near.clear()
                far.clear()
                self.ticks += 1
                self.paired += int(signal.paired)
                self.compute_ms += signal.ms
                if monotonic() - stamp > 0.20 or self.closed.is_set():
                    continue
                self.last = signal
                if signal.action in ("BARGE_IN", "BACKCHANNEL"):
                    self.notify(signal)
        except Exception:
            if not self.closed.is_set():
                self.notify(None)
        finally:
            self.ready.clear()
            while True:
                try:
                    self._queue.get_nowait()
                except Empty:
                    break

    def close(self):
        self.closed.set()

    def wait_closed(self):
        if self._worker.is_alive():
            self._worker.join(2)
        return not self._worker.is_alive()
