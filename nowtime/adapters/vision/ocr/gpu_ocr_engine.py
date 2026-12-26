"""Private offline PP-OCRv6 small process. Run with the isolated CUDA interpreter only."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

_HASHES = {
    "det": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "rec": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
}
_PROVIDER = "CUDAExecutionProvider"
_DET_H, _DET_W = 1024, 1280
_BATCH, _REC_H, _REC_W = 8, 48, 320


def _session(root, stage, profile=None):
    # Verify the same bytes we load. No model discovery, external data or downloads.
    weights = (root / f"PP-OCRv6_{stage}_small.onnx").read_bytes()
    if hashlib.sha256(weights).hexdigest() != _HASHES[stage]:
        raise ValueError("Unexpected OCR model")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.log_severity_level = 3
    if profile is not None:  # Only used by the synthetic installation check.
        options.enable_profiling = True
        options.profile_file_prefix = str(profile / stage)
    cuda = {
        "device_id": 0,
        "gpu_mem_limit": 1024**3,
        "cudnn_conv_algo_search": "HEURISTIC",
        "cudnn_conv_use_max_workspace": "0",
    }
    session = ort.InferenceSession(weights, sess_options=options, providers=[(_PROVIDER, cuda)])
    if session.get_providers()[0] != _PROVIDER:
        raise RuntimeError("CUDA provider failed")
    session.disable_fallback()
    return session


class Engine:
    """Detect horizontal UI text in the current frame. Recognize only new text crops."""

    def __init__(self, models, dlls, profile=None):
        """在隔离进程中加载 CUDA、cuDNN 和已校验的检测与识别模型。"""
        cuda, cudnn = dlls
        self._libraries = [os.add_dll_directory(str(path)) for path in dict.fromkeys(dlls)]
        ort.set_default_logger_severity(3)
        ort.preload_dlls(directory=str(cuda), cudnn=False)
        ort.preload_dlls(directory=str(cudnn), cuda=False)
        cv2.setNumThreads(2)
        self.det = _session(models, "det", profile)
        self.rec = _session(models, "rec", profile)
        chars = self.rec.get_modelmeta().custom_metadata_map["character"].split("\n")
        self.characters = ["", *chars, " "]
        if len(self.characters) != self.rec.get_outputs()[0].shape[2]:
            raise ValueError("Unexpected OCR vocabulary")
        self.det_image = np.zeros((1, 3, _DET_H, _DET_W), np.float32)
        self.rec_image = np.zeros((_BATCH, 3, _REC_H, _REC_W), np.float32)
        self.det.run(None, {"x": self.det_image})
        self.rec.run(None, {"x": self.rec_image})
        self.previous = {}

    def _regions(self, image):
        """只在确实丢弃轮廓或第 97 个合格框时报告截断，保留检测阶段的依据。"""
        height, width = image.shape[:2]
        scale = min(_DET_W / width, _DET_H / height, 2)
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        self.det_image.fill(0)
        normalized = cv2.resize(image, (w, h)).astype(np.float32)
        normalized *= 1 / 127.5
        normalized -= 1
        self.det_image[0, :, :h, :w] = normalized.transpose(2, 0, 1)
        heat = self.det.run(None, {"x": self.det_image})[0][0, 0, :h, :w]
        mask = cv2.dilate((heat > 0.3).astype(np.uint8), np.ones((2, 2), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        limits = ["contours"] if len(contours) > 384 else []
        for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:384]:
            x, y, dx, dy = cv2.boundingRect(contour)
            if min(dx, dy) < 3 or dy > 2 * dx:
                continue
            if heat[y : y + dy, x : x + dx].mean() < 0.38:
                continue
            pad = 0.65 * dx * dy / (dx + dy)
            left = max(0, round((x - pad) * width / w))
            top = max(0, round((y - pad) * height / h))
            right = min(width, round((x + dx + pad) * width / w))
            bottom = min(height, round((y + dy + pad) * height / h))
            if right - left >= 4 and bottom - top >= 4:
                if len(boxes) == 96:
                    limits.append("boxes")
                    break
                boxes.append((left, top, right, bottom))
        return sorted(boxes, key=lambda b: (b[1], b[0])), limits

    def _recognize(self, crops):
        self.rec_image.fill(0)
        for i, crop in enumerate(crops):
            h, w = crop.shape[:2]
            width = min(_REC_W, max(1, round(_REC_H * w / h)))
            line = cv2.resize(crop, (width, _REC_H)).astype(np.float32)
            self.rec_image[i, :, :, :width] = (line / 127.5 - 1).transpose(2, 0, 1)
        scores = self.rec.run(None, {"x": self.rec_image})[0][: len(crops)]
        for line in scores:
            tokens = line.argmax(axis=1)
            keep = (tokens != 0) & np.r_[True, tokens[1:] != tokens[:-1]]
            if not keep.any():
                yield "", 0
                continue
            text = "".join(self.characters[t] for t in tokens[keep]).strip()
            score = float(line[keep, tokens[keep]].mean())
            yield text, score

    def read(self, jpeg):
        """保留安装诊断使用的行列表接口。"""
        return self.scan(jpeg)["lines"]

    def scan(self, jpeg):
        """把截断与识别失败分开报告。低分内容只返回位置，不返回不可靠文本。"""
        if not jpeg.startswith(b"\xff\xd8"):
            raise ValueError("JPEG required")
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None or max(image.shape[:2]) > 4096:
            raise ValueError("Invalid frame")
        height, width = image.shape[:2]
        boxes, limits = self._regions(image)
        keys, new, current = [], {}, {}
        for left, top, right, bottom in boxes:
            crop = image[top:bottom, left:right]
            key = (crop.shape, hashlib.blake2b(crop.tobytes(), digest_size=16).digest())
            keys.append(key)
            if key in self.previous:
                current[key] = self.previous[key]
            else:
                new[key] = crop
        missing = list(new)
        for i in range(0, len(missing), _BATCH):
            batch = missing[i : i + _BATCH]
            recognized = self._recognize([new[key] for key in batch])
            current.update(zip(batch, recognized, strict=True))
        self.previous = current
        result, unread = [], []
        for key, box in zip(keys, boxes, strict=True):
            text, score = current[key]
            rect = [round(1000 * p / s) for p, s in zip(box, (width, height) * 2, strict=True)]
            if rect[0] >= rect[2] or rect[1] >= rect[3]:
                if "geometry" not in limits:
                    limits.append("geometry")
            elif text and len(text) <= 160 and text.isprintable() and 0.70 <= score <= 1.0001:
                result.append([text, rect, min(1.0, round(score, 4))])
            else:
                unread.append(rect)
        return {"lines": result, "limits": limits, "unread": unread}


def main():
    """使用父进程提供的模型与运行库读取管道中的图像。"""
    engine = Engine(Path(sys.argv[1]), (Path(sys.argv[2]), Path(sys.argv[3])))
    output = sys.stdout.buffer
    output.write(b"ready\n")
    output.flush()
    while packet := sys.stdin.buffer.readline(4 * 1024 * 1024 + 1):
        if not packet.endswith(b"\n"):
            raise ValueError("Truncated frame")
        lines = engine.scan(base64.b64decode(packet[:-1], validate=True))
        output.write(json.dumps(lines, ensure_ascii=False).encode("utf-8") + b"\n")
        output.flush()
        del lines, packet


if __name__ == "__main__":
    main()
