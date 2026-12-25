"""Timed local ASR -> Flash -> PCM -> preemption with injected, public test audio only."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import wave
from collections import deque
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from probe_deepseek import fixture

from nowtime.application import session as realtime
from nowtime.application.modes.duplex import DeepRoom


def run(profile="adaptive", long=False, ack=False):
    with wave.open(io.BytesIO(fixture())) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        recording = wav.readframes(160000)
        sample = recording[112000:] if long else recording[:83200]
    cue = b""
    if ack:
        raw = (Path(__file__).resolve().parents[2] / "build" / "voice-cue-test.wav").read_bytes()
        if (
            hashlib.sha256(raw).hexdigest()
            != "388f5905698837db0972c09d5ead64e0b06276e3e1ca2a002905e6ca2e0279a7"
        ):
            raise ValueError("Unexpected cue fixture")
        with wave.open(io.BytesIO(raw)) as file:
            cue = file.readframes(16000)
    app = QCoreApplication.instance() or QCoreApplication([])
    session = realtime.Session(
        realtime.Options(
            None,
            mic=True,
            deep="stella",
            early=True,
            fast=profile != "legacy",
            adaptive=profile == "adaptive",
        ),
        Mock(),
    )
    owner = Mock(
        closing=False,
        muted_turn=False,
        busy=False,
        working=False,
        narrating=False,
        pending=None,
        steps=[],
        stop=Event(),
        generation=0,
        action_fence=realtime.ActionFence(),
    )
    owner.cfg.headphones = owner.cfg.read_aloud = True
    owner.panel.entry.toPlainText.return_value = ""
    events = []
    stop = Event()

    def hold():
        owner.generation += 1
        owner.busy = False
        room.cancel()

    def direct(words):
        events.append(("committed", monotonic()))
        hold()
        owner.question = words
        session.begin(words)
        owner.busy = True
        room.request()

    def message(token, kind, value):
        if kind == "finish":
            session.complete(value)
            owner.busy = False
        if kind == "error":
            events.append(("failure", monotonic()))

    owner.launch = lambda func: Thread(target=func, daemon=True).start()
    owner.hold = hold
    owner.direct = direct
    owner.on_message = message

    def log(job, kind, _value):
        if kind == "final" and ack and _value == "对":
            events.append(("ack_final", monotonic()))
        if kind == "chunk" and not any(k == "model" for k, t in events):
            events.append(("model", monotonic()))
        if kind in {"onset", "quiet", "final", "listening", "error", "tts_error", "speaking"}:
            events.append((kind, monotonic()))

    def pump(record, render):  # virtual device clock
        at = monotonic()
        frames = deque(sample[i : i + 320] for i in range(0, len(sample), 320))
        overlap = False
        while not stop.is_set():
            out = bytearray(480)
            render(out, 240, None, None)
            if any(out) and not overlap:
                overlap = True
                events.append(("inject", monotonic()))
                # The test signal starts after 650 ms of ambient noise in the file.
                frames.extend(recording[i : i + 320] for i in range(20800, 57600, 320))
            block = frames.popleft() if frames else bytes(320)
            if any(out) and any(block):
                events.append(("overlap", monotonic()))
            record(block, 160, None, None)
            if not frames and not overlap and not any(name == "sample_end" for name, _ in events):
                events.append(("sample_end", monotonic()))
            at += 0.01
            stop.wait(max(0, at - monotonic()))

    def overlap_pump(record, render):
        # One authentic streaming response. Wait for audio before injecting the
        # acknowledgment, and require further audible output before a correction.
        at = monotonic()
        voice = other = False
        frames = deque()
        carry = 0
        while not stop.is_set():
            out = bytearray(480)
            render(out, 240, None, None)
            audible = max(memoryview(out).cast("h")) > 120
            if audible and not voice:
                voice = True
                events.append(("voice", monotonic()))
                frames.extend(cue[i : i + 320] for i in range(0, len(cue), 320))
            if audible and room.floor.kept and not other:
                carry += 1
                if carry == 15:
                    assert not frames
                    other = True
                    events.append(("inject", monotonic()))
                    frames.extend(recording[i : i + 320] for i in range(20800, 57600, 320))
            block = frames.popleft() if frames else bytes(320)
            if audible and max(memoryview(block).cast("h")) > 120:
                events.append(("overlap" if other else "ack_overlap", monotonic()))
            record(block, 160, None, None)
            at += 0.01
            stop.wait(max(0, at - monotonic()))

    def wait_for(predicate, limit):
        deadline = monotonic() + limit
        while monotonic() < deadline:
            app.processEvents()
            if any(k in {"error", "tts_error", "failure"} for k, t in events):
                break
            if predicate():
                return
            sleep(0.005)
        raise RuntimeError("未得到预期事件")

    with patch("sounddevice.RawInputStream") as mic, patch("sounddevice.RawOutputStream") as sink:
        mic.return_value.__enter__.return_value.active = True
        sink.return_value.__enter__.return_value.active = True
        room = owner.deep = DeepRoom(owner, session)
        room.signal.ready.connect(lambda values: log(*values))
        try:
            detector = room.floor.detector
            room.start_workers()
            wait_for(lambda: owner.listening is True, 10)
            if detector:
                wait_for(detector.ready.is_set, 8)
            worker = Thread(
                target=overlap_pump if ack else pump,
                args=(mic.call_args.kwargs["callback"], sink.call_args.kwargs["callback"]),
                daemon=True,
            )
            worker.start()
            if ack:
                direct("请用四句简短的中文口语讲解雨后的彩虹是怎么形成的。")
                wait_for(owner.stop.is_set, 25)
            else:
                wait_for(
                    lambda: any(name == "inject" for name, _ in events) and owner.stop.is_set(), 25
                )
            wait_for(lambda: room.active is None and not room.pending, 1.5)
            first = {name: t for name, t in reversed(events)}
            if ack:
                assert room.sent == 1 and room.floor.kept == room.floor.yielded == 1
                assert (
                    first["voice"]
                    <= first["ack_overlap"]
                    < first["ack_final"]
                    < first["inject"]
                    <= first["overlap"]
                )
                return dict(
                    profile="ack",
                    model_requests=room.sent,
                    acknowledgments=room.floor.kept,
                    paired_ticks=detector.paired,
                    continued_audible_ms=150,
                    ack_overlap_blocks=sum(k == "ack_overlap" for k, t in events),
                    next_injection_to_cancel_ms=round(1000 * (monotonic() - first["inject"])),
                )
            assert first["overlap"] >= first["inject"]
            assert first["sample_end"] < first["committed"] <= room.first_pcm
            assert sum(k == "committed" for k, _ in events) == 1
            if long:
                assert room.joins >= 1
            onset = next(t for k, t in events if k == "onset" and t >= first["inject"])
            return dict(
                profile=profile,
                long=long,
                joined=room.joins,
                early_audio_hits=room.audio_hits,
                paired_ticks=detector.paired if detector else 0,
                turn_ticks=detector.ticks if detector else 0,
                dropped=detector.dropped if detector else 0,
                semantic_yields=room.floor.yielded,
                sample_end_to_model_ms=round((first["model"] - first["sample_end"]) * 1000),
                sample_end_to_final_ms=round((first["committed"] - first["sample_end"]) * 1000),
                final_to_token_ms=round((room.first_token - first["committed"]) * 1000),
                final_to_pcm_ms=round((room.first_pcm - first["committed"]) * 1000),
                sample_end_to_render_ms=round((first["inject"] - first["sample_end"]) * 1000),
                vad_to_cancel_observed_ms=round((monotonic() - onset) * 1000),
                injection_to_cancel_observed_ms=round((monotonic() - first["inject"]) * 1000),
                overlap=True,
                early_hits=room.reused,
                requests=room.sent,
            )
        except Exception:
            print("events:", [k for k, t in events if k != "overlap"])
            raise
        finally:
            stop.set()
            if "worker" in locals():
                worker.join(1)
            room.close()
            room.join()
            session.close()
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Billable. Public sample only, no user devices.",
    )
    parser.add_argument("--profile", choices=("legacy", "fast", "adaptive"), default="adaptive")
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=1)
    parser.add_argument(
        "--long", action="store_true", help="Use the longer public sentence with multiple pauses"
    )
    parser.add_argument(
        "--ack",
        action="store_true",
        help="Interject a vetted Mandarin cue into a live DeepSeek answer, then interrupt it",
    )
    args = parser.parse_args()
    if args.ack and (args.long or args.profile != "adaptive"):
        parser.error("ack requires the adaptive profile alone")
    if args.long and args.profile != "adaptive":
        parser.error("long replay requires adaptive mode")
    for _ in range(args.repeat):
        print(json.dumps(run(args.profile, args.long, args.ack)), flush=True)
