"""Verify kernel placement on synthetic data. Run only with build/ocr-venv's interpreter."""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path


def main():
    """用与 OCR 子进程相同的路径验证两组卷积实际在 GPU 执行。"""
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    from nowtime.adapters.vision.ocr import gpu_ocr

    cache = root / "build" / "ocr-cache"
    cache.mkdir(parents=True, exist_ok=True)
    dlls = gpu_ocr._runtime()
    if dlls is None:
        raise RuntimeError("Incomplete OCR runtime.")
    os.environ["CUDA_CACHE_PATH"] = str(cache)
    os.environ["PATH"] = os.pathsep.join([*map(str, dlls), os.environ["PATH"]])
    import cv2
    import numpy as np

    from nowtime.adapters.vision.ocr.gpu_ocr_engine import Engine

    engine = Engine(gpu_ocr._MODELS, dlls, cache)
    image = np.full((600, 960, 3), 255, np.uint8)
    cv2.putText(image, "Test 29", (32, 140), cv2.FONT_HERSHEY_SIMPLEX, 2, (52, 56, 59), 3)
    _, buf = cv2.imencode(".jpg", image)
    if not engine.read(buf.tobytes()):
        raise RuntimeError("Blank OCR result on the synthetic fixture.")
    for name, session in (("det", engine.det), ("rec", engine.rec)):
        profile = Path(session.end_profiling())
        if (
            profile.resolve().parent != cache.resolve()
            or not profile.name.startswith(name + "_")
            or profile.suffix != ".json"
        ):
            raise RuntimeError("Unexpected profile path.")
        try:
            events = json.loads(profile.read_text(encoding="utf-8"))
            providers = Counter(
                event["args"]["provider"]
                for event in events
                if event.get("cat") == "Node"
                and event.get("args", {}).get("provider")
                and "Conv" in event["args"]["op_name"]
            )
            print(f"{name} convolution events: {dict(providers)}")
            if not providers["CUDAExecutionProvider"]:
                raise RuntimeError(f"No convolution executed on CUDA for {name}.")
        finally:
            profile.unlink()


if __name__ == "__main__":
    main()
