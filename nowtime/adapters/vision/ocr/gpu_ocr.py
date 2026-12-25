"""Optional local screen reader. One bounded worker per explicitly shared scope."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from nowtime.paths import PATHS

_BUILD = PATHS.cache
_PYTHON = PATHS.ocr_runtime / ("python.exe" if PATHS.installed else "Scripts/python.exe")
_ENGINE = Path(__file__).with_name("gpu_ocr_engine.py")
_MODELS = PATHS.ocr_models / "NowTimeOCR" / "PP-OCRv6-small-3.10.1"
_DLL_FILE = _BUILD / "ocr-cuda-dir.txt"
_MAX_IMAGE = 4 * 1024 * 1024
_MAX_REPLY = 256 * 1024


def _runtime():
    """检查模型和两个 DLL 目录，兼容旧版共用同一目录的配置。"""
    try:
        if PATHS.installed:
            if "ocr" not in PATHS.features:
                return None
            nvidia = PATHS.ocr_runtime / "Lib/site-packages/nvidia"
            paths = [nvidia / "cu13/bin/x86_64", nvidia / "cudnn/bin"]
        else:
            paths = _DLL_FILE.read_text(encoding="utf-8-sig").strip().splitlines()
        if len(paths) not in (1, 2):
            return None
        cuda, cudnn = Path(paths[0]), Path(paths[-1])
        if (
            _PYTHON.is_file()
            and _ENGINE.is_file()
            and cuda.is_absolute()
            and cudnn.is_absolute()
            and (cudnn / "cudnn64_9.dll").is_file()
            and (cuda / "cudart64_13.dll").is_file()
            and all((_MODELS / f"PP-OCRv6_{stage}_small.onnx").is_file() for stage in ("det", "rec"))
        ):
            return cuda, cudnn
    except (OSError, ValueError):
        pass
    return None


def available() -> bool:
    """Local installation check only. The child verifies weights and actual CUDA support."""
    return _runtime() is not None


@dataclass(frozen=True)
class Line:
    text: str = field(repr=False)
    box: tuple[int, int, int, int]  # l,t,r,b in the full image, normalized to 0..1000
    score: float

    @property
    def label(self) -> str:
        """For local highlighting only. A glyph cannot establish checkbox state."""
        return self.text[1:].lstrip() if self.text.startswith(("□", "☐", "☑", "☒")) else self.text


def _decode(raw: bytes) -> tuple[Line, ...]:
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) > 96:
        raise ValueError
    lines = []
    for value in values:
        if not isinstance(value, list) or len(value) != 3:
            raise ValueError
        text, box, score = value
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > 160
            or not text.isprintable()
            or not isinstance(box, list)
            or len(box) != 4
            or any(type(x) is not int for x in box)
            or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)
            or type(score) not in (int, float)
            or not 0.70 <= score <= 1
        ):
            raise ValueError
        lines.append(Line(text, tuple(box), score))
    return tuple(lines)


def _key(frame):
    # Watch increments version on every sample, even when the image is identical.
    # Only reuse an exact match, never just the fuzzy "changed" flag.
    image = getattr(frame, "image", None)
    if not isinstance(image, str) or not 0 < len(image) <= _MAX_IMAGE:
        return None
    snap = getattr(frame, "snapshot", None)
    return (
        getattr(snap, "hwnd", None),
        getattr(snap, "pid", None),
        getattr(snap, "identities", None),
        frame.title,
        frame.rect,
        image,
    )


def _launch():
    """只向 OCR 子进程传递已验证的 DLL 目录和本机模型目录。"""
    dlls = _runtime()
    if dlls is None:
        raise FileNotFoundError
    # No provider credentials, selected window titles or user data in the environment or argv.
    root = Path(os.environ["SystemRoot"])
    temp = _BUILD / "tmp"
    cache = _BUILD / "ocr-cache"
    for directory in (temp, cache):
        directory.mkdir(parents=True, exist_ok=True)
    env = {
        "SystemRoot": str(root),
        "WINDIR": str(root),
        "TEMP": str(temp),
        "TMP": str(temp),
        "CUDA_CACHE_PATH": str(cache),
        "PATH": os.pathsep.join(map(str, (*dlls, root / "System32", root))),
    }
    return subprocess.Popen(
        [str(_PYTHON), "-I", "-B", "-X", "utf8", str(_ENGINE), str(_MODELS), *map(str, dlls)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=_BUILD,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


class Worker:
    """Never block audio or the UI. Superseded frames have no publish path."""

    def __init__(self):
        self._cv = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="Local OCR", daemon=True)
        self._started = self._closed = self._failed = False
        self._process = None
        self._timer = None
        self._key = self._pending = None
        self._version = -1
        self._lines = ()

    @property
    def failed(self):
        with self._cv:
            return self._failed

    def submit(self, frame):
        key = _key(frame)
        with self._cv:
            if self._closed or self._failed:
                return
            if frame is not None:
                if frame.version < self._version:
                    return
                self._version = frame.version
            if self._key == key:
                return
            self._key = self._pending = key
            self._lines = ()
            if key is not None and not self._started:
                self._started = True
                self._thread.start()
            self._cv.notify()

    def latest(self, frame) -> tuple[Line, ...]:
        key = _key(frame)
        with self._cv:
            if key is None or frame.version < self._version or self._key != key:
                return ()
            return self._lines

    def _timeout(self):
        with self._cv:
            if self._timer is threading.current_thread() and self._process and not self._closed:
                self._failed = True
                self._key = self._pending = None
                self._lines = ()
                self._process.kill()

    @contextmanager
    def _deadline(self, seconds):
        timer = threading.Timer(seconds, self._timeout)
        with self._cv:
            if self._closed:
                raise OSError
            self._timer = timer
            timer.start()
        try:
            yield
        finally:
            with self._cv:
                self._timer = None
                timer.cancel()
                if self._failed:
                    raise TimeoutError

    def _run(self):
        proc = None
        try:
            proc = _launch()
            with self._cv:
                if self._closed:
                    return
                self._process = proc
            # Initial CUDA compilation may take seconds. Don't send a stale frame while warming.
            with self._deadline(90):
                if proc.stdout.readline(32) not in (b"ready\n", b"ready\r\n"):
                    raise OSError
            while True:
                with self._cv:
                    self._cv.wait_for(lambda: self._closed or self._pending is not None)
                    if self._closed:
                        return
                    job, self._pending = self._pending, None
                data = job[-1].encode("ascii")
                if b"\r" in data or b"\n" in data:
                    raise ValueError
                with self._deadline(10):
                    proc.stdin.write(data + b"\n")
                    proc.stdin.flush()
                    raw = proc.stdout.readline(_MAX_REPLY)
                    if not raw.endswith(b"\n"):
                        raise OSError
                    result = _decode(raw)
                with self._cv:
                    if job is self._key and not self._closed and not self._failed:
                        self._lines = result
                del data, raw, result, job
        except Exception:
            with self._cv:
                if not self._closed:
                    self._failed = True
                self._pending = self._key = None
                self._lines = ()
        finally:
            with self._cv:
                self._process = None
            if proc is not None:
                with proc:
                    if proc.poll() is None:
                        proc.kill()

    def close(self):
        with self._cv:
            self._closed = True
            self._key = self._pending = None
            self._lines = ()
            self._cv.notify()
            if self._process is not None and self._process.poll() is None:
                self._process.kill()

    def wait_closed(self, timeout=2.0) -> bool:
        if self._thread.is_alive():
            self._thread.join(timeout)
        return not self._thread.is_alive()
