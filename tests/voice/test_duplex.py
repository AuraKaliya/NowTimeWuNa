"""Offline echo/double-talk tests. No device, TTS, network or persisted mixes."""

from tests.support.paths import PROJECT_ROOT
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import sounddevice as sd

from nowtime.adapters.audio import voice
from nowtime.adapters.audio.duplex import (
    FRAME,
    FRAME_BYTES,
    RATE,
    SILENCE,
    AudioClock,
    Duplex,
    PlaybackReference,
)

SAMPLE = PROJECT_ROOT / "build" / "voice-asr-test.wav"


def delayed(samples, count):
    return np.pad(samples, (count, 0))[: len(samples)]


def rms(samples):
    return float(np.sqrt(np.mean(samples.astype(float) ** 2)))


def echo(samples, delay_ms):
    start = delay_ms * (RATE // 1000)
    return delayed(samples, start) * 0.40 + delayed(samples, start + 77) * 0.12


def measure(far, user, delay_ms, *, model=None, interrupt=False, headphones=False):
    """Run callbacks on a simulated clock. Keep 30ms of DAC lead."""
    far = far.copy()
    mic = echo(far, delay_ms) + user
    duplex = Duplex()
    reference = PlaybackReference()
    decoder = voice._Decoder(model, RATE) if model is not None else None
    clean, events = [], []
    for index in range(len(mic) // FRAME):
        future = (index + 3) * FRAME
        reference.push(
            (index + 3) / 100, far[future : future + FRAME].astype(np.int16).tobytes() or SILENCE
        )
        block = mic[index * FRAME : (index + 1) * FRAME].clip(-32768, 32767).astype(np.int16)
        data, edge = duplex.process(block.tobytes(), reference.take(index / 100), headphones)
        clean.append(np.frombuffer(data, dtype=np.int16))
        if edge:
            events.append((index, edge, True))
            if interrupt and edge == "onset":
                far[future + FRAME :] = 0
                mic = echo(far, delay_ms) + user
        if decoder:
            event = decoder.feed(data)
            if event:
                events.append((index, *event))
    return np.concatenate(clean), events


class DuplexTests(unittest.TestCase):
    def test_independent_clock_epochs_and_jitter(self):
        capture = AudioClock(output=False)
        render = AudioClock(output=True)
        with patch("nowtime.adapters.audio.duplex.time.monotonic", return_value=1.0):
            a = capture.stamp(SimpleNamespace(currentTime=100.05, inputBufferAdcTime=100), FRAME)
            b = render.stamp(SimpleNamespace(currentTime=600, outputBufferDacTime=600.03), FRAME)
            self.assertAlmostEqual(b - a, 0.08)
            self.assertAlmostEqual(
                capture.stamp(SimpleNamespace(currentTime=100.05, inputBufferAdcTime=100), FRAME) - a,
                0.01,
            )
        ref = PlaybackReference()
        ref.push(b, b"future")
        self.assertEqual(ref.take(a), SILENCE)
        self.assertEqual(ref.take(a + 0.05), b"future")
        ref.push(b, b"stale")
        self.assertEqual(ref.take(a + 1), SILENCE)

    @patch("sounddevice.RawOutputStream")
    def test_actual_callback_references_only_scheduled_frames(self, stream):
        signal = bytes(2 * FRAME_BYTES + 10)
        ref = PlaybackReference()
        written = []

        def drive():
            args = stream.call_args.kwargs
            for _ in range(4):
                buf = bytearray(FRAME_BYTES)
                try:
                    args["callback"](buf, FRAME, None, None)
                except sd.CallbackStop:
                    args["finished_callback"]()
                    break
                finally:
                    written.append(bytes(buf))
            return stream.return_value

        stream.return_value.__enter__.side_effect = drive
        voice._play(signal, threading.Event(), Mock(), ref)
        self.assertEqual(len(written), 3)
        self.assertEqual([block for _, block in ref.frames], written)
        self.assertEqual(b"".join(written), signal.ljust(FRAME_BYTES * 3, b"\0"))

    def test_noise_and_silence_do_not_start_a_turn(self):
        rng = np.random.default_rng(120)
        floor = rng.normal(size=RATE * 2, scale=170)
        for headphones in (True, False):
            _, events = measure(np.zeros_like(floor), floor, 0, headphones=headphones)
            self.assertFalse(events)

    @unittest.skipUnless(SAMPLE.exists(), "put the recorded test fixture in build")
    def test_speaker_echo_sweep_and_simultaneous_speech(self):
        source = self.sample()
        for delay in (30, 90, 150, 250):
            with self.subTest(delay_ms=delay):
                data, events = measure(source, np.zeros_like(source), delay)
                before = rms(echo(source, delay))
                self.assertLess(rms(data), before / 10)
                self.assertEqual(events, [])
        user = delayed(source, 3 * RATE)
        data, events = measure(source, user, 90)
        self.check_edges(user, events)
        self.assertGreater(rms(data), rms(user) * 0.35)
        _, events = measure(np.zeros_like(source), source, 0, headphones=True)
        latency_ms = self.check_edges(source, events)
        print(f"Simulated headphones: onset after {latency_ms} ms")

    @unittest.skipUnless(
        SAMPLE.exists() and voice.model_path().is_dir(), "requires speech fixture and ASR"
    )
    def test_echo_does_not_transcribe_and_interruption_keeps_first_words(self):
        model = voice._load_model()
        source = self.sample()
        _, events = measure(source, np.zeros_like(source), 90, model=model)
        self.assertFalse(events)
        for start in (3, 4):
            user = delayed(source, start * RATE)
            _, events = measure(source, user, 90, model=model, interrupt=True)
            latency_ms = self.check_edges(user, events)
            print(f"Simulated double-talk at +{start}s: onset after {latency_ms} ms")
            partial = next(i for i, kind, _ in events if kind == "partial")
            self.assertLess(events[0][0], partial)
            self.assertIn("MONDAY", next(text for _, kind, text in events if kind == "final"))

    def check_edges(self, user, events):
        start = next(i for i, frame in enumerate(user.reshape(-1, FRAME)) if rms(frame) > 100)
        self.assertEqual(events[0][1:], ("onset", True))
        self.assertGreaterEqual(events[0][0], start)
        self.assertLess(events[0][0] - start, 25)
        self.assertIn("quiet", [kind for _, kind, _ in events])
        return (events[0][0] - start + 1) * 10

    @staticmethod
    def sample():
        with wave.open(str(SAMPLE)) as f:
            signal = np.frombuffer(f.readframes(10 * RATE), dtype=np.int16).astype(float)
        return signal


if __name__ == "__main__":
    unittest.main()
