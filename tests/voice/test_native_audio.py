"""Exercise the native audio path offline. Sound devices never open during these tests."""

from tests.support.paths import PROJECT_ROOT
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from nowtime.adapters.audio.duplex import FRAME, RATE, SILENCE
from nowtime.adapters.audio.pcm import _MAX_BYTES, OUT_BYTES, OUT_FRAME, ZERO, NativeAudio, _Downsample

SAMPLE = PROJECT_ROOT / "build" / "voice-asr-test.wav"


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.cv = threading.Condition()
        self.mic = self.enterContext(patch("sounddevice.RawInputStream"))
        self.speaker = self.enterContext(patch("sounddevice.RawOutputStream"))
        for stream in (self.mic, self.speaker):
            stream.return_value.__enter__.return_value.active = True
        self.no_asr = self.enterContext(patch("nowtime.adapters.audio.voice._load_model", side_effect=AssertionError))
        self.no_tts = self.enterContext(patch("nowtime.adapters.audio.voice._Narrator", side_effect=AssertionError))
        self.audio = NativeAudio(self.capture_event, headphones=True)

    def tearDown(self):
        self.audio.close()
        self.assertTrue(self.audio.wait_closed())
        self.no_asr.assert_not_called()
        self.no_tts.assert_not_called()

    def capture_event(self, kind, value):
        if kind == "onset":
            self.pending_at_onset = self.audio.pending
        with self.cv:
            self.events.append((kind, value))
            self.cv.notify_all()

    def wait(self, test):
        with self.cv:
            self.assertTrue(self.cv.wait_for(test, timeout=2), [k for k, _ in self.events])

    def packets(self):
        with self.cv:
            return [v for k, v in self.events if k == "pcm"]

    def open(self):
        self.audio.start()
        self.audio.start()
        self.wait(lambda: ("listening", True) in self.events)
        for stream, rate in ((self.mic, 16000), (self.speaker, 24000)):
            self.assertEqual(stream.call_count, 1)
            args = stream.call_args.kwargs
            self.assertEqual(
                (args["samplerate"], args["blocksize"], args["dtype"], args["channels"]),
                (rate, rate // 100, "int16", 1),
            )
        self.record = self.mic.call_args.kwargs["callback"]
        self.output = self.speaker.call_args.kwargs["callback"]

    def run_block(self, capture=SILENCE):
        out = bytearray(OUT_BYTES)
        self.output(out, OUT_FRAME, None, None)
        self.record(capture, FRAME, None, None)
        return bytes(out)

    def test_continuous_even_silent_input_and_independent_mute(self):
        self.open()
        self.audio.play(ZERO * 16)
        self.assertTrue(self.audio.pending)
        for _ in range(4):
            self.run_block()
        self.wait(lambda: len(self.packets()) == 2)
        self.assertIn(("speaking", True), self.events)
        self.audio.set_muted(True)
        self.audio.play(ZERO * 4)
        self.assertFalse(self.audio.pending)
        for _ in range(4):
            self.assertEqual(self.run_block(), ZERO)
        self.wait(lambda: len(self.packets()) == 4)
        self.assertEqual(self.packets(), [SILENCE * 2] * 4)
        self.wait(lambda: ("speaking", False) in self.events)
        self.audio.set_muted(False)
        self.audio.play(ZERO * 5)
        self.assertTrue(self.audio.pending)
        self.audio.stop_playback()
        self.assertFalse(self.audio.pending)

    def test_arbitrary_network_splits_and_tail_padding(self):
        self.open()
        # Opaque byte positions for a transport test. These never reach a device.
        total = 4 * OUT_BYTES + 26
        chunks = bytes(range(256)) * 10
        pcm = chunks[:total]
        cursor = 0
        for edge in (1, 235, 241, 723, 962, 1011, total):
            self.audio.play(pcm[cursor:edge])
            cursor = edge
        output = b"".join(self.run_block() for _ in range(5))
        self.assertEqual(output, pcm.ljust(5 * OUT_BYTES, b"\0"))
        self.assertEqual(self.run_block(), ZERO)
        self.wait(lambda: len(self.packets()) == 3)
        self.assertTrue(any(k == "level" and v > 0 for k, v in self.events))

    def test_stop_flushes_half_sample_and_queue(self):
        self.open()
        self.audio.play(b"\xff" + ZERO * 5)
        self.audio.stop_playback()
        self.audio.play(ZERO * 3)
        self.assertEqual(self.run_block(), ZERO)
        self.audio.close()
        self.audio.play(ZERO * 5)
        self.assertFalse(self.audio.pending)
        self.assertTrue(self.audio.wait_closed())
        self.assertIn(("listening", False), self.events)
        self.assertFalse(any(k == "error" for k, _ in self.events))
        with self.assertRaises(RuntimeError):
            self.audio.start()

    def test_device_failure_releases_other_device_and_masks_details(self):
        self.mic.side_effect = OSError("private details")
        self.audio.start()
        self.assertTrue(self.audio.wait_closed())
        errors = [v for k, v in self.events if k == "error"]
        self.assertEqual(len(errors), 1)
        self.assertNotIn("private", errors[0])
        self.assertNotIn(("listening", True), self.events)
        self.speaker.return_value.__exit__.assert_called_once()

    def test_playback_budget_rejects_stale_audio(self):
        self.open()
        self.audio.play(bytes(_MAX_BYTES + 1))
        self.assertTrue(self.audio.wait_closed())
        self.assertFalse(self.audio.pending)
        self.assertTrue(any(k == "error" and "积压" in v for k, v in self.events))

    def test_driver_lost_input_ends_session(self):
        self.open()
        self.record(SILENCE, FRAME, None, SimpleNamespace(input_overflow=True))
        self.assertTrue(self.audio.wait_closed())
        self.assertTrue(any(k == "error" for k, v in self.events))
        self.assertFalse(self.packets())

    @unittest.skipUnless(SAMPLE.is_file(), "requires recorded fixture")
    def test_render_path_rate_conversion_continuous_across_callbacks(self):
        with wave.open(str(SAMPLE)) as w:
            source = np.frombuffer(w.readframes(RATE * 2), dtype="<i2").astype(float)
        up = np.interp(np.arange(0, len(source), 2 / 3), np.arange(len(source)), source).astype("<i2")
        convert = _Downsample()
        out = b"".join(convert.process(block.tobytes()) for block in up.reshape(-1, OUT_FRAME))
        down = np.frombuffer(out, dtype="<i2")
        self.assertEqual(len(down), len(source))
        # Linear phase, 30 taps of delay on the 48 kHz grid = 10 samples at 16 kHz.
        self.assertGreater(np.corrcoef(down[10:], source[:-10])[0, 1], 0.98)
        self.assertEqual(convert.process(ZERO)[60:], SILENCE[60:])

    @unittest.skipUnless(SAMPLE.is_file(), "requires recorded fixture")
    def test_real_vad_clears_pending_output_before_onset_without_dropping_input(self):
        with wave.open(str(SAMPLE)) as w:
            source = np.frombuffer(w.readframes(RATE * 2), dtype="<i2")
        self.open()
        up = np.interp(np.arange(0, len(source), 2 / 3), np.arange(len(source)), source).astype("<i2")
        self.audio.play(up.tobytes() * 2)
        onset_frame = None
        # Headphones preserve microphone bytes while model audio is being played.
        for i, pair in enumerate(source.reshape(-1, 2 * FRAME)):
            output = b"".join(self.run_block(frame.tobytes()) for frame in pair.reshape(2, FRAME))
            self.wait(lambda i=i: len(self.packets()) == i + 1)
            if onset_frame is not None:
                self.assertEqual(output, ZERO * 2)
                break
            if ("onset", True) in self.events:
                onset_frame = i
        self.assertIsNotNone(onset_frame)
        self.assertFalse(self.pending_at_onset)
        self.assertEqual(b"".join(self.packets()), source[: (onset_frame + 2) * 2 * FRAME].tobytes())
        self.assertFalse(any(k == "error" for k, v in self.events))

    def test_duplex_silence_never_triggers_speaking_or_delays_speech(self):
        self.audio = NativeAudio(self.capture_event, headphones=True, overlap=True)
        self.open()
        self.audio.play(ZERO * 300)
        self.assertEqual(len(self.audio._queue) - self.audio._cursor, 25 * OUT_BYTES)
        self.run_block()
        self.run_block()
        self.wait(lambda: len(self.packets()) == 1)
        self.assertFalse(self.audio.pending)
        self.assertNotIn(("speaking", True), self.events)
        self.assertEqual(self.packets(), [SILENCE * 2])

    @unittest.skipUnless(SAMPLE.is_file(), "requires recorded fixture")
    def test_duplex_avoids_vad_hard_cut_and_preserves_stream_continuity(self):
        self.audio = NativeAudio(self.capture_event, headphones=True, overlap=True)
        with wave.open(str(SAMPLE)) as w:
            raw = np.frombuffer(w.readframes(RATE * 3), dtype="<i2")
        speech = (
            np.interp(np.arange(0, len(raw), 2 / 3), np.arange(len(raw)), raw).astype("<i2").tobytes()
        )
        self.open()
        start = next(
            i
            for i in range(0, len(speech), OUT_BYTES)
            if np.max(np.abs(np.frombuffer(speech[i : i + OUT_BYTES], dtype="<i2"))) > 1600
        )
        excerpt = speech[start : start + 70 * OUT_BYTES]
        head = excerpt[: 10 * OUT_BYTES]
        self.audio.play(head)
        self.audio._interrupt()
        self.assertEqual(self.run_block() + self.run_block(), head[: 2 * OUT_BYTES])
        self.wait(lambda: len(self.packets()) == 1)
        self.assertIn(("speaking", True), self.events)
        self.audio.play(excerpt[10 * OUT_BYTES :])
        self.audio._interrupt()
        self.assertEqual(len(self.audio._queue) - self.audio._cursor, 25 * OUT_BYTES)
        first = self.run_block()
        self.assertEqual(first[:2], head[2 * OUT_BYTES : 2 * OUT_BYTES + 2])
        self.assertEqual(first[-2:], excerpt[-24 * OUT_BYTES - 2 : -24 * OUT_BYTES])
        self.assertEqual(self.run_block(), excerpt[-24 * OUT_BYTES : -23 * OUT_BYTES])
        self.audio.stop_playback()
        self.assertFalse(self.audio.pending)
        self.assertEqual(self.run_block(), ZERO)

    @unittest.skipUnless(SAMPLE.is_file(), "requires recorded fixture")
    def test_raw_24k_playback_echo_and_16k_double_talk(self):
        self.audio = NativeAudio(self.capture_event)
        with wave.open(str(SAMPLE)) as w:
            raw = np.frombuffer(w.readframes(RATE * 6), dtype="<i2").astype(float)
        up = np.interp(np.arange(0, len(raw), 2 / 3), np.arange(len(raw)), raw).astype("<i2")

        def delay(count):
            return np.pad(raw, (count, 0))[: len(raw)]

        # 30 ms DAC lookahead + 90 ms echo path, plus a fainter reflection.
        echo = delay(12 * FRAME) * 0.4 + delay(12 * FRAME + 77) * 0.12
        user = delay(3 * RATE)
        mic = (echo + user).clip(-32768, 32767).astype("<i2")
        clock = 0.0
        self.audio._dac.stamp = lambda *_: clock + 0.030
        self.audio._adc.stamp = lambda *_: clock
        self.open()
        self.audio.play(up.tobytes())
        for i, pair in enumerate(mic.reshape(-1, 2 * FRAME)):
            for frame in pair.reshape(2, FRAME):
                self.run_block(frame.tobytes())
                clock += 0.01
            self.wait(lambda i=i: len(self.packets()) == i + 1)
            if ("onset", True) in self.events:
                break
        clean = np.frombuffer(b"".join(self.packets()), dtype="<i2").astype(float)
        self.assertIn(("onset", True), self.events)
        self.assertFalse(self.pending_at_onset)
        begin = next(i for i, x in enumerate(user.reshape(-1, FRAME)) if np.sqrt(np.mean(x * x)) > 100)
        self.assertGreaterEqual(clock, begin * 0.01)
        self.assertLess(clock, begin * 0.01 + 0.26)
        self.assertLess(np.linalg.norm(clean[: 3 * RATE]), np.linalg.norm(echo[: 3 * RATE]) * 0.15)
