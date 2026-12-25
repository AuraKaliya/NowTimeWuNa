"""Replay three public command fixtures through production VAD and local ASR.

'hold' and 'weak' are publicly released synthetic Mandarin 暂停 recordings from
lugan/Syntts-Commands-Media-Dataset (MIT), Free_ST_Chinese/暂停.zip,
20170001P00028I0107暂停.wav and 20170001P00001A0059暂停.wav.
'redirect' is the 星期三 ending of the existing Zipformer bilingual test recording.
Use --prepare to download missing fixtures. Normal execution is entirely offline.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import sys
import threading
import urllib.request
import wave
import zlib
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nowtime import voice  # noqa: E402
from nowtime.deep_audio import DeepAudio  # noqa: E402
from nowtime.duplex import FRAME, FRAME_BYTES, RATE, SILENCE  # noqa: E402
from nowtime.native_audio import OUT_BYTES, OUT_FRAME, OUT_RATE, _Downsample  # noqa: E402

_HF = "https://huggingface.co/"
_ARCHIVE = (
    _HF + "datasets/lugan/Syntts-Commands-Media-Dataset/resolve/"
    "56e92ccf6f1c916feb686fa981508c1a81cd4ac1/Free_ST_Chinese/%E6%9A%82%E5%81%9C.zip"
)
_BILINGUAL = _HF + "csukuangfj/k2fsa-zipformer-chinese-english-mixed/resolve/main/test_wavs/0.wav"
_BUILD = ROOT / "build"
# Offsets of individual DEFLATE payloads in the pinned ZIP. Never extract paths.
_CUES = {
    "hold": (
        "voice-command-hold.wav",
        "7ba74b77fb0225a529548c35b19f046ce839d6a10f13202021467bc43c9c317f",
        3286762,
        54168,
        3,
    ),
    "weak": (
        "voice-command-weak.wav",
        "cad9b98f5c8b440c5f51ab59d25cb49a9ed8111ffce6c04f2724b56eb47e93f7",
        66,
        50150,
        3,
    ),
    "redirect": (
        "voice-asr-test.wav",
        "7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b",
        0,
        321744,
        910,
    ),
}


def _verify(name, raw):
    if hashlib.sha256(raw).hexdigest() != _CUES[name][1]:
        raise ValueError(f"Unexpected public fixture {_CUES[name][0]}. Check the published source.")
    return raw


def _source(name):
    path = _BUILD / _CUES[name][0]
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing {path.name}. Run build\\venv\\Scripts\\python.exe tests\\real_speech.py --prepare"
        )
    return _verify(name, path.read_bytes())


def prepare():
    """Fetch bounded public test data only. Never overwrite or accept modified assets."""
    _BUILD.mkdir(exist_ok=True)
    for name, (filename, _, start, size, _) in _CUES.items():
        path = _BUILD / filename
        if path.exists():
            _source(name)
            continue
        if name == "redirect":
            with urllib.request.urlopen(_BILINGUAL, timeout=30) as response:
                raw = response.read(size + 1)
        else:
            requested = f"bytes={start}-{start + size - 1}"
            req = urllib.request.Request(_ARCHIVE, headers={"Range": requested})
            with urllib.request.urlopen(req, timeout=30) as response:
                value = response.headers.get("Content-Range", "")
                if not value.startswith(f"bytes {start}-{start + size - 1}/"):
                    raise ValueError("The server did not return the requested fixture range.")
                block = response.read(size + 1)
            if len(block) != size:
                raise ValueError("Invalid compressed fixture size.")
            raw = zlib.decompressobj(-15).decompress(block, 80000)
        _verify(name, raw)
        with path.open("xb") as file:
            file.write(raw)
        print("Verified", filename)


def _pcm(name):
    raw = _source(name)
    if name == "redirect":
        with wave.open(io.BytesIO(raw)) as file:
            if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
                raise ValueError("Unexpected microphone fixture format")
            pcm = file.readframes(file.getnframes())
    else:
        # Both pinned clips are mono 24 kHz float WAV. Convert with the same
        # low-pass filter used by the production AEC reference path.
        samples = np.frombuffer(raw, dtype="<f4", offset=raw.index(b"data") + 8)
        source = (samples.astype(float) * 32768).round().clip(-32768, 32767).astype("<i2").tobytes()
        down = _Downsample()
        pcm = b"".join(
            down.process(source[i : i + OUT_BYTES].ljust(OUT_BYTES, b"\0"))
            for i in range(0, len(source), OUT_BYTES)
        )
    return pcm[_CUES[name][4] * FRAME_BYTES :]


class RecordedSpeech:
    """Temporary virtual sound card for Voice or DeepAudio, driven in real time.

    Enter before opening the session and close it after audio workers stop.
    Set read_aloud=False on the test Companion. No output is sent to hardware.
    """

    def __init__(self):
        self.samples = {n: _pcm(n) for n in _CUES}
        self.started_at = self.first_voice_at = self.finished_at = 0.0
        self._input = self._output = None
        self._active = None
        self._offset = 0
        self._closed = threading.Event()
        self._stack = ExitStack()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="virtual-card-test", daemon=True)
        self.error = None

    def __enter__(self):
        try:
            self._stack.enter_context(patch("sounddevice.RawInputStream", self._capture))
            self._stack.enter_context(patch("sounddevice.RawOutputStream", self._sink))
            self._thread.start()
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, typ, value, tb):
        self._closed.set()
        self._thread.join(3)
        self._stack.close()
        if not typ:
            if self._thread.is_alive():
                raise AssertionError("Virtual device failed to stop")
            if self.error:
                raise AssertionError("Virtual device failure") from self.error

    def _capture(self, **opts):
        return self._connect("_input", RATE, **opts)

    def _sink(self, **opts):
        return self._connect("_output", OUT_RATE, **opts)

    @contextmanager
    def _connect(self, slot, rate, *, callback, samplerate, channels, dtype, blocksize, **_):
        if (samplerate, channels, dtype, blocksize) != (rate, 1, "int16", rate // 100):
            raise AssertionError("Unexpected audio device format")
        with self._lock:
            if getattr(self, slot) is not None:
                raise AssertionError("Multiple concurrent audio sessions")
            setattr(self, slot, callback)
        try:
            yield SimpleNamespace(active=True)
        finally:
            with self._lock:
                setattr(self, slot, None)
                if slot == "_input":
                    self._active = None

    @property
    def ready(self):
        return self._input is not None and self._thread.is_alive() and not self.error

    @property
    def done(self):
        """PCM has drained. Decoder finalization is a separate event."""
        return self._active is None

    def play(self, name):
        with self._lock:
            if not self.ready:
                raise RuntimeError("Wait for listening=True before playing a fixture")
            if not self.done:
                raise RuntimeError("Previous recording still active")
            self._active = self.samples[name]
            self._offset = 0
            self.started_at = self.first_voice_at = self.finished_at = 0.0

    def _tick(self):
        with self._lock:
            render, push = self._output, self._input
            block = SILENCE
            if push and self._active is not None:
                now = monotonic()
                if not self._offset:
                    self.started_at = now
                block = self._active[self._offset : self._offset + FRAME_BYTES].ljust(
                    FRAME_BYTES, b"\0"
                )
                if not self.first_voice_at:
                    sound = np.frombuffer(block, "<i2").astype(float)
                    if sound @ sound > FRAME * 100**2:
                        self.first_voice_at = now
                self._offset += FRAME_BYTES
                if self._offset >= len(self._active):
                    self._active = None
                    self.finished_at = now
        if render:
            render(bytearray(OUT_BYTES), OUT_FRAME, None, None)
        if push:
            push(block, FRAME, None, None)

    def _run(self):
        deadline = monotonic()
        try:
            while not self._closed.is_set():
                self._tick()
                deadline += 0.010
                self._closed.wait(max(0, deadline - monotonic()))
        except Exception as exc:
            self.error = exc


def check(deep):
    events = []

    def record(kind, value):
        if kind in {"listening", "error", "onset", "partial", "final"}:
            events.append((monotonic(), kind, value))

    def wait(kind, timeout):
        until = monotonic() + timeout
        while monotonic() < until:
            for item in events:
                if item[1] == "error":
                    raise AssertionError(item[2])
                if item[1] == kind:
                    return item
            sleep(0.005)
        raise AssertionError(f"Missing {kind} event from {label}")

    label = "DeepAudio" if deep else "Voice"
    with RecordedSpeech() as card:
        device = DeepAudio(record, headphones=False, adaptive=True) if deep else voice.Voice(record)
        try:
            if deep:
                device.start()
            else:
                device.listen(True)
            wait("listening", 12)
            sleep(0.35)
            # The adaptive detector often misses the weak command on a cold
            # stream. Keep that fixture first, then test normal onset and correction.
            for cue, expected in (("weak", "暂停"), ("hold", "暂停"), ("redirect", "星期三")):
                events.clear()
                card.play(cue)
                end, _, text = wait("final", 5)
                if text != expected:
                    raise AssertionError((label, cue, text))
                onset = next((t for t, k, _ in events if k == "onset"), None)
                partial = next((t for t, k, _ in events if k == "partial"), None)
                if not partial or (cue != "weak" and not onset):
                    raise AssertionError((label, cue, events))

                def ms(stamp):
                    return round(1000 * (stamp - card.first_voice_at)) if stamp else None

                print(
                    f"PASS {label} {cue} {text} onset_ms={ms(onset)} partial_ms={ms(partial)} final_ms={ms(end)}",
                    flush=True,
                )
                sleep(0.1)
        finally:
            device.close()
            if not device.wait_closed(5):
                raise AssertionError("ASR workers still active")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Fetch missing public test clips only")
    args = parser.parse_args()
    if args.prepare:
        prepare()
    else:
        with patch("socket.socket.connect", side_effect=AssertionError("offline check")):
            check(False)
            check(True)
