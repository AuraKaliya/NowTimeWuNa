"""设备与推理分开调度，仅向应用提供输入事件与转写。"""

from __future__ import annotations

import threading
from collections import deque
from time import monotonic

from nowtime.adapters.audio import voice
from nowtime.application.ports.audio import FinalText
from nowtime.adapters.audio.duplex import RATE
from nowtime.adapters.audio.pcm import NativeAudio

# At 20 ms per packet, never decode more than 600 ms behind the speaker.
_LIMIT = 30
_MAX_AGE = _LIMIT * 0.020
_LAG = "本地语音识别积压，已停止收音。请降低系统负载后重试。"


class DeepAudio:
    """每条识别流独占麦克风，模型推理不阻塞起声和停止通知。"""

    def __init__(self, emit: voice.EventSink, *, observer=None):
        """不对外公开麦克风原始音频。"""
        self._emit = emit
        self._observer = observer
        self._io = NativeAudio(self._device)
        self._cv = threading.Condition()
        self._closed = False
        self._started = False
        self._listening = False
        self._generation = 0
        self._received = self._onset_sample = 0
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
                if self._observer:
                    self._observer(value)
                self._received += len(value) // 2  # 单声道 int16，每个样本两字节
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
                self._generation += 1
                self._onset_sample = self._received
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
                        kind, text = result
                        if kind == "final" and generation and type(decoder.final_token_sample) is int:
                            text = FinalText(text, covers_onset=decoder.final_token_sample > self._onset_sample)
                        self._emit(kind, text)
        except Exception:
            self._finish("本地语音识别不可用，请检查识别模型及运行环境，必要时运行 Setup.ps1。")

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
                self._emit("listening", False)

    def close(self):
        self._finish()

    def wait_closed(self, timeout=2.0):
        deadline = monotonic() + timeout
        if self._worker.is_alive() and self._worker is not threading.current_thread():
            self._worker.join(max(0.0, deadline - monotonic()))
        finished = self._io.wait_closed(max(0.0, deadline - monotonic()))
        return finished and not self._worker.is_alive()


class Voice:
    """普通输入框可反复开关麦克风，复用与实时协作相同的识别器。"""

    def __init__(self, on_event: voice.EventSink):
        """会话身份用于隔离关闭后到达的设备和转写通知。"""
        self._notify = on_event
        self._lock = threading.RLock()
        self._current = None
        self._retiring = []
        self._closed = False

    @property
    def capturing(self):
        """包括加载识别模型到实际开始采集的时间。"""
        with self._lock:
            return self._current is not None

    def listen(self, enabled: bool):
        """停止旧流后仍保留其回收责任，避免重开时误收前一次的事件。"""
        def receive(kind, value):
            with self._lock:
                if self._current is not stream or self._closed:
                    return
                if kind == "error" or (kind == "listening" and not value):
                    self._current = None
                    self._retiring.append(stream)
                self._notify(kind, value)

        with self._lock:
            if self._closed or bool(enabled) == self.capturing:
                return
            self._retiring = [item for item in self._retiring if not item.wait_closed(0)]
            if enabled:
                self._current = stream = DeepAudio(receive)
                stream.start()
                return
            previous, self._current = self._current, None
            self._retiring.append(previous)
        # 不能持有身份锁等待识别线程，识别回调也会检查当前身份。
        previous.close()

    def close(self):
        """终止收音并拒绝新请求。"""
        with self._lock:
            self._closed = True
            current, self._current = self._current, None
            if current:
                self._retiring.append(current)
        if current:
            current.close()

    def wait_closed(self, timeout=2.0):
        """在共同期限内核对全部设备与识别线程的退出。"""
        deadline = monotonic() + timeout
        with self._lock:
            streams = list(self._retiring)
            if self._current:
                streams.append(self._current)
        done = True
        for item in streams:
            done = item.wait_closed(max(0, deadline - monotonic())) and done
        return done
