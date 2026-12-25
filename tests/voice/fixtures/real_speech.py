"""Replay three public command fixtures through production VAD and local ASR.

'hold' and 'weak' are publicly released synthetic Mandarin 暂停 recordings from
lugan/Syntts-Commands-Media-Dataset (MIT), Free_ST_Chinese/暂停.zip,
20170001P00028I0107暂停.wav and 20170001P00001A0059暂停.wav.
'redirect' is the 星期三 ending of the existing Zipformer bilingual test recording.
Use --prepare to download missing fixtures. Normal execution is entirely offline.
"""

from __future__ import annotations

from tests.support.recordings import RecordedSpeech, _BUILD, _CUES, _source, _verify

import argparse
import urllib.request
import zlib
from time import monotonic, sleep
from unittest.mock import patch


from nowtime.adapters.audio import voice  # noqa: E402
from nowtime.adapters.audio.streaming_asr import DeepAudio  # noqa: E402

_HF = "https://huggingface.co/"
_ARCHIVE = (
    _HF + "datasets/lugan/Syntts-Commands-Media-Dataset/resolve/"
    "56e92ccf6f1c916feb686fa981508c1a81cd4ac1/Free_ST_Chinese/%E6%9A%82%E5%81%9C.zip"
)
_BILINGUAL = _HF + "csukuangfj/k2fsa-zipformer-chinese-english-mixed/resolve/main/test_wavs/0.wav"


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
