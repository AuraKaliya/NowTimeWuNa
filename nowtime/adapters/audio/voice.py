"""本机中英流式识别与可切换的麦克风会话。"""

from __future__ import annotations

import os
import threading
from time import monotonic
from collections.abc import Callable
from pathlib import Path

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
    """每次收音使用独立识别流，临时转写允许修订。"""

    def __init__(self, model, rate: int):
        self._model = model
        self._rate = rate
        self.reset()

    def reset(self):
        """开流时预置 160 毫秒静音，避免立即开口的短句缺少声学上下文。"""
        import numpy as np

        self._stream = self._model.create_stream()
        self._stream.accept_waveform(self._rate, np.zeros(self._rate * 160 // 1000, dtype=np.float32))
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


class Voice:
    """普通输入框可反复开关麦克风，复用与实时协作相同的识别器。"""

    def __init__(self, on_event: EventSink):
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
        from nowtime.adapters.audio.streaming_asr import DeepAudio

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
