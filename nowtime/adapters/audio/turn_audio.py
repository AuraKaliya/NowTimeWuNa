"""可选的本机句尾检测，只给只读预分析提供时机提示。"""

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
    complete: float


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


class TurnAudio:
    """每两个输入包分析一次。检测器不可用时，保留常规静音等待。"""

    def __init__(self):
        """单独限制积压，迟到的提示不得影响操作权限。"""
        self.closed = Event()
        self.ready = Event()
        self._queue = Queue(maxsize=24)
        self._worker = Thread(target=self._run, daemon=True, name="NowTime local duplex detector")
        self._seq = 0
        self.ticks = self.dropped = 0
        self.last = None

    def start(self):
        self._worker.start()

    def __call__(self, near):
        if self.ready.is_set() and not self.closed.is_set():
            self._seq += 1
            try:
                self._queue.put_nowait((self._seq, monotonic(), near))
            except Full:
                self.dropped += 1

    def _run(self):
        try:
            net = load_detector()
            near = bytearray()
            last = 0
            self.ready.set()
            while not self.closed.is_set():
                try:
                    seq, stamp, mic = self._queue.get(timeout=0.1)
                except Empty:
                    continue
                if monotonic() - stamp > 0.20:
                    self.dropped += 1
                    continue
                if seq != last + 1:
                    net.reset_turn()
                    near.clear()
                last = seq
                near.extend(mic)
                if len(near) < 1280:
                    continue
                net.push_audio(np.frombuffer(near, dtype="<i2").astype(np.float32) / 32768.0)
                near.clear()
                result = net.tick()
                self.ticks += 1
                if monotonic() - stamp <= 0.20 and not self.closed.is_set():
                    self.last = Cue(stamp, result.p_complete)
        except Exception:
            self.last = None
        finally:
            self.ready.clear()
            while True:
                try:
                    self._queue.get_nowait()
                except Empty:
                    break

    def close(self):
        self.closed.set()

    def wait_closed(self, timeout=2):
        """允许界面以零等待核实旧检测线程已经退出。"""
        if self._worker.is_alive():
            self._worker.join(timeout)
        return not self._worker.is_alive()
