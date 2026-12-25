"""Two public recordings in a virtual duplex device. No HTTP, physical devices or capture."""

from __future__ import annotations

from tests.support.paths import PROJECT_ROOT

import argparse
import hashlib
import io
import json
import os
import sys
import wave
from pathlib import Path
from threading import Event
from time import perf_counter, sleep
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import QCoreApplication

ROOT = PROJECT_ROOT
from nowtime.application import session as realtime  # noqa: E402
from nowtime.application.modes.duplex import DeepRoom  # noqa: E402


def sample(name, digest):
    data = (ROOT / "build" / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unexpected fixture")
    with wave.open(io.BytesIO(data)) as f:
        assert f.getframerate() == 16000 and f.getsampwidth() == 2 and f.getnchannels() == 1
        return f.readframes(f.getnframes())


def verify(offset=0):
    other = sample(
        "voice-asr-test.wav", "7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b"
    )
    cue = sample(
        "voice-cue-test.wav", "388f5905698837db0972c09d5ead64e0b06276e3e1ca2a002905e6ca2e0279a7"
    )
    history = np.frombuffer(other, dtype="<i2").astype(float)
    reference = (
        np.interp(np.arange(0, len(history) - 1, 2 / 3), np.arange(len(history)), history)
        .astype("<i2")
        .tobytes()
    )
    # "对", wait beyond final ASR, then start an independent correction.
    delta = offset // 10
    inp = bytes(32000 + delta * 320) + cue[:32000] + bytes(56000) + other[20800:104000]
    app = QCoreApplication.instance() or QCoreApplication([])
    s = realtime.Session(realtime.Options(None, deep="stella", mic=True, adaptive=True), Mock())
    owner = Mock(
        closing=False,
        busy=False,
        working=False,
        pending=None,
        muted_turn=False,
        stop=Event(),
        action_fence=realtime.ActionFence(),
        near=False,
        narrating=True,
    )
    owner.cfg.headphones = owner.cfg.read_aloud = True
    owner.listening = False
    owner.panel.entry.toPlainText.return_value = ""
    edges = []
    votes = []
    initials = []
    finals = []
    errors = []
    drops = []

    def record(job, kind, value):
        if kind == "onset":
            edges.append(perf_counter())
        if kind == "acoustic" and value:
            votes.append(value.action)
        if kind == "partial":
            initials.append(value == "对")
        if kind == "final":
            finals.append(value == "对")
        if kind in ("error", "tts_error"):
            errors.append(kind)

    def hold():
        owner.stop.set()
        drops.append(perf_counter())
        r.cancel()

    owner.hold = hold
    with (
        patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
        patch("socket.socket.connect", side_effect=AssertionError("network forbidden")) as network,
        patch("nowtime.application.modes.duplex.DeepSpeaker", return_value=Mock(pending=False)),
        patch("sounddevice.RawInputStream") as mic,
        patch("sounddevice.RawOutputStream") as sink,
    ):
        mic.return_value.__enter__.return_value.active = True
        sink.return_value.__enter__.return_value.active = True
        r = owner.deep = DeepRoom(owner, s)
        r.signal.ready.connect(lambda values: record(*values))
        d = r.floor.detector
        try:
            d.start()
            r.io.start()
            until = perf_counter() + 10
            while not owner.listening or not d.ready.is_set():
                app.processEvents()
                if perf_counter() > until or errors:
                    raise AssertionError("Models did not load")
                sleep(0.01)
            render = sink.call_args.kwargs["callback"]
            push = mic.call_args.kwargs["callback"]
            r.io.play(reference)
            start = perf_counter()
            overlaps = 0
            ducks = []
            restored = []
            for i in range(len(inp) // 320):
                block = inp[320 * i : 320 * i + 320]
                out = bytearray(480)
                render(out, 240, None, None)
                if i == 375 + delta:
                    assert r.floor.kept == 1 and r.io.pending and not drops and not owner.direct.called
                    assert len(edges) == 1 and finals and all(finals) and any(initials)
                    assert ducks and restored and overlaps
                if 150 + delta <= i <= 340 + delta:
                    baseline = reference[i * 480 : i * 480 + 480]
                    if max(np.abs(np.frombuffer(baseline, dtype="<i2").astype(float))) > 150:
                        ratio = np.linalg.norm(
                            np.frombuffer(out, dtype="<i2").astype(float)
                        ) / np.linalg.norm(np.frombuffer(baseline, dtype="<i2").astype(float))
                        if 0.28 <= ratio <= 0.32:
                            ducks.append(i)
                        if ducks and ratio > 0.99:
                            restored.append(i)
                        if max(np.abs(np.frombuffer(block, dtype="<i2").astype(float))) > 200:
                            overlaps += 1
                push(block, 160, None, None)
                app.processEvents()
                if drops or errors:
                    break
                sleep(max(0, start + (i + 1) / 100 - perf_counter()))
            assert len(edges) >= 2 and drops and not errors and not r.io.pending
            assert r.floor.yielded == 1 and d.paired and not owner.direct.called
            assert not r.sent and not network.called
            return dict(
                offset_ms=offset,
                acknowledgments=r.floor.kept,
                overlap_blocks=overlaps,
                attenuated_blocks=len(ducks),
                recovered_blocks=len(restored),
                vad_to_stop_ms=round(1000 * (drops[0] - edges[1])),
                injection_to_stop_ms=round(1000 * (drops[0] - start - 3.75 - offset / 1000)),
                model_ticks=d.ticks,
                paired_ticks=d.paired,
                mean_tick_ms=round(d.compute_ms / d.ticks, 2),
                dropped=d.dropped,
                interrupt_votes=votes.count("BARGE_IN"),
                acknowledgment_votes=votes.count("BACKCHANNEL"),
            )
        except Exception:
            print(
                "onsets",
                len(edges),
                "acknowledgment matches",
                initials,
                finals,
                "accepted",
                r.floor.kept,
                "votes",
                set(votes),
                "actions",
                len(drops),
                "errors",
                errors,
                "ducks",
                len(ducks),
                "restores",
                len(restored),
                "overlap",
                overlaps,
            )
            raise
        finally:
            r.close()
            r.join()
            s.close()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    application = QCoreApplication([])
    for offset in range(0, 320, 40) if args.sweep else [0]:
        print(json.dumps(verify(offset)), flush=True)
