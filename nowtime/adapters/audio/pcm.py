"""本机识别与原生模型共用的单向麦克风输入。"""

from __future__ import annotations

from collections import deque
from threading import Event, Lock, Thread
from time import monotonic

from nowtime.adapters.audio.duplex import FRAME, FRAME_BYTES, RATE, SpeechActivity


class NativeAudio:
    """仅在显式启动后打开麦克风。设备线程先通知起声，再交付每 20 毫秒的输入。"""

    def __init__(self, emit):
        """每次会话拥有独立队列。回调不做推理或访问网络。"""
        self._emit = emit
        self._closed = Event()
        self._ready = Event()
        self._lock = Lock()
        self._thread = Thread(target=self._run, name="nowtime-mic", daemon=True)
        self._started = False
        self._input = deque(maxlen=50)
        self._fault = ""

    def start(self):
        """禁止在同一个已结束的会话上重新打开设备。"""
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("语音会话已结束。")
            if not self._started:
                self._started = True
                self._thread.start()

    def close(self):
        """通知采集线程退出，设备由创建线程释放。"""
        self._closed.set()
        self._ready.set()

    def wait_closed(self, timeout=2):
        """只等待本次采集，避免工作线程等待自身。"""
        from threading import current_thread

        if self._thread.is_alive() and self._thread is not current_thread():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def _capture(self, data, frames, timing, status):
        """音频缺口可能改变指令含义，禁止把缺口两侧拼成一条指令。"""
        if self._closed.is_set():
            return
        if (frames != FRAME or len(data) != FRAME_BYTES or len(self._input) >= self._input.maxlen
                or getattr(status, "input_overflow", False)):
            self._fault = "麦克风数据不连续，已停止收音。请降低系统负载后重试。"
        else:
            self._input.append(bytes(data))
        self._ready.set()

    def _process(self, mic):
        """连续收音，包括等待模型、执行操作和读取结果期间。"""
        processor = SpeechActivity()
        packet = bytearray()
        last_mic = monotonic()
        while not self._closed.is_set():
            self._ready.wait(0.05)
            self._ready.clear()
            while self._input and not self._closed.is_set() and not self._fault:
                last_mic = monotonic()
                clean, edge = processor.process(self._input.popleft())
                if edge:
                    self._emit(edge, True)
                packet.extend(clean)
                if len(packet) == FRAME_BYTES * 2 and not self._closed.is_set():
                    self._emit("pcm", bytes(packet))
                    packet.clear()
            if self._fault:
                raise RuntimeError(self._fault)
            if not mic.active or monotonic() - last_mic > 1.5:
                self._fault = "麦克风已断开或停止响应，请检查系统默认输入设备。"
                raise RuntimeError(self._fault)

    def _run(self):
        """仅创建输入流。异常和主动结束都必须交还设备。"""
        try:
            import sounddevice as sd

            if self._closed.is_set():
                return
            with sd.RawInputStream(samplerate=RATE, blocksize=FRAME, channels=1, dtype="int16",
                                   latency="low", callback=self._capture) as mic:
                if not self._closed.is_set():
                    self._emit("listening", True)
                    self._process(mic)
        except Exception:
            if not self._closed.is_set():
                self._emit("error", self._fault or "麦克风不可用，请检查权限和默认输入设备。")
        finally:
            self.close()
            self._input.clear()
            self._emit("listening", False)
