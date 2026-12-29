"""本机中英流式识别的模型定位、加载与解码。"""

from __future__ import annotations

import os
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
        self._padding = self._rate * 160 // 1000
        self._stream.accept_waveform(self._rate, np.zeros(self._padding, dtype=np.float32))
        self.final_token_sample = None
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
            # 时间戳相对识别段，起声相对麦克风流。先换到同一采样位置再重置识别段。
            self.final_token_sample = None
            if text and hasattr(m, "get_result_all"):
                result = m.get_result_all(s)
                stamps = result.timestamps
                if isinstance(stamps, (list, tuple)) and stamps:
                    self.final_token_sample = round((result.start_time + stamps[-1]) * self._rate) - self._padding
            m.reset(s)
            self._previous = ""
            return ("final", text) if text else None
        if text and text != self._previous:
            self._previous = text
            return "partial", text
        return None
