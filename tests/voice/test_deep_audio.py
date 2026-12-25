"""Local-only duplex path. All device interfaces are replaced before construction."""

from tests.support.paths import PROJECT_ROOT
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from nowtime.adapters.audio import voice
from nowtime.adapters.audio.streaming_asr import _LIMIT, DeepAudio
from nowtime.adapters.audio.duplex import FRAME, FRAME_BYTES, RATE, SILENCE
from nowtime.adapters.audio.pcm import OUT_BYTES, OUT_FRAME, ZERO, NativeAudio, _Downsample

SAMPLE = PROJECT_ROOT / "build" / "voice-asr-test.wav"


class DeepAudioTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.cv = threading.Condition()
        self.mic = self.enterContext(patch("sounddevice.RawInputStream"))
        self.speaker = self.enterContext(patch("sounddevice.RawOutputStream"))
        for device in self.mic, self.speaker:
            device.return_value.__enter__.return_value.active = True
        self.audio = DeepAudio(self.receive, headphones=True)

    def tearDown(self):
        self.audio.close()
        self.assertTrue(self.audio.wait_closed())
        self.assertNotIn("pcm", [kind for kind, _ in self.events])

    def receive(self, kind, value):
        with self.cv:
            self.events.append((kind, value))
            self.cv.notify_all()

    def wait(self, check, timeout=3.0):
        with self.cv:
            self.assertTrue(self.cv.wait_for(check, timeout), [k for k, _ in self.events])

    def opening(self):
        self.audio.start()
        self.audio.start()
        self.wait(lambda: ("listening", True) in self.events, 6)
        self.assertEqual(self.mic.call_count, 1)
        self.assertEqual(self.speaker.call_count, 1)
        self.record = self.mic.call_args.kwargs["callback"]
        self.output = self.speaker.call_args.kwargs["callback"]

    def tick(self, pcm=SILENCE):
        buf = bytearray(OUT_BYTES)
        self.output(buf, OUT_FRAME, None, None)
        self.record(pcm, FRAME, None, None)
        return bytes(buf)

    def mocks(self):
        self.enterContext(patch.object(voice, "_load_model"))
        decoder = self.enterContext(patch.object(voice, "_Decoder")).return_value
        decoder.feed.return_value = None
        return decoder

    def adaptive(self, receiver=None, *, headphones=True, observer=None):
        self.audio.close()
        self.audio = DeepAudio(
            receiver or self.receive, headphones=headphones, adaptive=True, observer=observer
        )

    def input_only(self, observer=None):
        self.audio.close()
        self.speaker.side_effect = AssertionError("Output devices are unavailable")
        self.audio = DeepAudio(
            self.receive, headphones=True, adaptive=True, observer=observer, input_only=True
        )
        self.audio.start()
        self.audio.start()
        self.wait(lambda: ("listening", True) in self.events, 6)
        self.speaker.assert_not_called()
        self.assertEqual(self.mic.call_count, 1)
        self.record = self.mic.call_args.kwargs["callback"]

    def test_input_only_ignores_speaker_controls_and_keeps_observer_aligned(self):
        observed = []
        decoder = self.mocks()
        decoder.feed.return_value = ("partial", "测试")
        self.input_only(lambda raw, ref: observed.append((raw, ref)))
        self.audio.set_muted(True)
        self.audio.set_muted(False)
        self.audio.duck(True)
        self.audio.play(ZERO * 5)
        self.assertFalse(self.audio.pending)
        self.audio.stop_playback()
        first = b"\x01\x00" * FRAME
        self.record(first, FRAME, None, None)
        self.record(SILENCE, FRAME, None, None)
        self.wait(lambda: ("partial", "测试") in self.events)
        self.assertEqual(observed, [(first, SILENCE), (SILENCE, SILENCE)])
        decoder.feed.assert_called_once_with(first + SILENCE)
        self.assertNotIn(("speaking", True), self.events)
        self.mic.return_value.__enter__.return_value.active = False
        self.wait(lambda: ("listening", False) in self.events)
        self.assertTrue(self.audio.wait_closed())
        errors = [v for k, v in self.events if k == "error"]
        self.assertEqual(len(errors), 1)
        self.assertNotIn("输出", errors[0])
        self.assertEqual(self.events.count(("listening", False)), 1)
        self.speaker.assert_not_called()

    def test_input_only_close_discards_pending_transcript_and_late_callback(self):
        decoder = self.mocks()
        entered, release = threading.Event(), threading.Event()

        def blocked(_):
            entered.set()
            release.wait(3)
            return "final", "迟到"

        decoder.feed.side_effect = blocked
        self.input_only()
        try:
            for _ in range(2):
                self.record(SILENCE, FRAME, None, None)
            self.assertTrue(entered.wait(1))
            self.audio.close()
            self.record(SILENCE, FRAME, None, SimpleNamespace(input_overflow=True))
        finally:
            release.set()
        self.assertTrue(self.audio.wait_closed())
        self.assertNotIn(("final", "迟到"), self.events)
        self.assertNotIn("error", [k for k, _ in self.events])
        self.assertEqual(self.events.count(("listening", False)), 1)
        self.mic.return_value.__exit__.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.audio.start()

    @unittest.skipUnless(SAMPLE.is_file() and voice.model_path().is_dir(), "needs recorded ASR fixture")
    def test_input_only_real_decoder_no_output_clock(self):
        with wave.open(str(SAMPLE)) as source:
            microphone = source.readframes(260 * FRAME) + SILENCE * 140
        self.input_only()
        deadline = time.monotonic()
        for offset in range(0, len(microphone), FRAME_BYTES):
            self.record(microphone[offset : offset + FRAME_BYTES], FRAME, None, None)
            deadline += 0.010
            time.sleep(max(0, deadline - time.monotonic()))
        self.wait(lambda: any(k == "final" for k, _ in self.events))
        stages = [k for k, _ in self.events]
        self.assertLess(stages.index("onset"), stages.index("partial"))
        self.assertLess(stages.index("quiet"), stages.index("final"))
        self.assertIn("MONDAY", next(v for k, v in self.events if k == "final"))
        self.assertNotIn("error", stages)
        self.assertFalse(self.audio.pending)
        self.speaker.assert_not_called()

    @staticmethod
    def recording():
        with wave.open(str(SAMPLE)) as source:
            raw = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(float)
        up = np.interp(np.arange(len(raw) * 3 // 2) * (2 / 3), np.arange(len(raw)), raw).astype("<i2")
        return raw, up

    def test_continuous_and_adaptive_modes_are_separate(self):
        with self.assertRaises(ValueError):
            NativeAudio(self.receive, overlap=True, adaptive=True)
        # The legacy mode stays unattenuated, then cuts all queued bytes on onset.
        self.mocks()
        self.opening()
        chunk = bytes(range(240)) * 2
        self.audio.play(chunk * 6)
        self.audio.duck(True)
        self.assertEqual(self.tick(), chunk)
        self.audio._io._interrupt()
        self.assertFalse(self.audio.pending)
        self.assertEqual(self.tick(), ZERO)

    @unittest.skipUnless(SAMPLE.is_file(), "needs recorded fixture")
    def test_ramps_are_reversible_and_keep_the_actual_echo_reference(self):
        self.adaptive()
        _, speech = self.recording()
        pcm = speech[80 * OUT_FRAME : 110 * OUT_FRAME].reshape(-1, OUT_FRAME)
        self.audio.play(pcm[:4].tobytes())
        self.audio._io._interrupt()
        self.assertTrue(self.audio.pending)
        self.audio.duck(True)
        self.audio.play(pcm[4:].tobytes())

        # Inspect the actual AEC input before starting a worker to consume that queue.
        def check(index, start, end):
            out = bytearray(OUT_BYTES)
            self.audio._io._render(out, OUT_FRAME, None, None)
            self.assertEqual(self.audio._io._rendered[-1][1], bytes(out))
            scaled = np.frombuffer(out, dtype="<i2")
            expected = pcm[index] * np.linspace(start, end, OUT_FRAME)
            np.testing.assert_allclose(scaled, expected, atol=1.01, rtol=0)
            self.assertTrue(np.any(scaled))

        check(0, 1.0, 0.65)
        self.audio.duck(False)  # A quick retraction must not jump to 100%.
        check(1, 0.65, 0.65 + 0.70 / 6)
        self.audio.duck(True)
        check(2, 0.65 + 0.70 / 6, 0.30 + 0.70 / 6)
        check(3, 0.30 + 0.70 / 6, 0.30)
        check(4, 0.30, 0.30)
        self.audio.duck(False)
        gains = np.linspace(0.30, 1, 7)
        for index in range(6):
            check(5 + index, gains[index], gains[index + 1])
        check(11, 1.0, 1.0)

    @unittest.skipUnless(SAMPLE.is_file(), "needs recorded fixture")
    def test_attenuate_first_packet_and_clear_gain_on_stop_or_mute(self):
        self.adaptive()
        self.mocks()
        self.opening()
        _, speech = self.recording()
        chunk = speech[80 * OUT_FRAME : 81 * OUT_FRAME].tobytes()
        self.audio.duck(True)
        self.audio.play(chunk * 10)
        np.testing.assert_allclose(
            np.frombuffer(self.tick(), dtype="<i2"), np.frombuffer(chunk, dtype="<i2") * 0.3, atol=1
        )
        self.audio.stop_playback()
        self.assertFalse(self.audio.pending)
        self.assertEqual(self.tick(), ZERO)
        self.audio.play(chunk * 5)
        self.assertEqual(self.tick(), chunk)
        self.audio.duck(True)
        self.audio.set_muted(True)
        self.audio.duck(True)
        self.audio.play(chunk * 5)
        self.assertEqual(self.tick(), ZERO)
        self.audio.set_muted(False)
        self.audio.play(chunk * 4)
        self.assertEqual(self.tick(), chunk)

    @unittest.skipUnless(SAMPLE.is_file() and voice.model_path().is_dir(), "needs recorded ASR fixture")
    def test_real_asr_while_other_voice_continues_and_recovers(self):
        # Headset simulation, 10 ms packets at real speed. A different recorded
        # passage is playing throughout the interruption. No speaker is opened.
        elapsed = {}

        def owner(kind, value):
            if kind == "onset":
                elapsed.setdefault("onset", time.perf_counter())
                self.audio.duck(True)
            elif kind == "quiet":
                self.audio.duck(False)
            self.receive(kind, value)

        self.adaptive(owner)
        mic, speech = self.recording()
        spoken = speech[580 * OUT_FRAME : 980 * OUT_FRAME]
        microphone = np.zeros(400 * FRAME, dtype="<i2")
        microphone[: 260 * FRAME] = mic[: 260 * FRAME]
        self.opening()
        self.audio.play(spoken.tobytes())
        blocks = []
        deadline = time.perf_counter()
        for frame in microphone.reshape(-1, FRAME):
            if "near" not in elapsed and np.sqrt(np.mean(frame.astype(float) ** 2)) > 100:
                elapsed["near"] = time.perf_counter()
            blocks.append(self.tick(frame.tobytes()))
            deadline += 0.010
            time.sleep(max(0, deadline - time.perf_counter()))
        self.wait(lambda: any(k == "final" for k, _ in self.events))
        words = next(v for k, v in self.events if k == "final")
        self.assertIn("MONDAY", words)
        self.assertIn(("quiet", True), self.events)
        self.assertNotIn("error", [k for k, v in self.events])
        self.assertNotIn(("speaking", False), self.events)
        out = np.frombuffer(b"".join(blocks), dtype="<i2")
        # Both streams have voiced data in this segment; all samples must be
        # present in order at 30% gain. After release they match byte for byte.
        active = slice(100 * OUT_FRAME, 135 * OUT_FRAME)
        self.assertGreater(np.mean(microphone[100 * FRAME : 135 * FRAME].astype(float) ** 2), 100**2)
        self.assertGreater(np.mean(out[active].astype(float) ** 2), 100**2)
        np.testing.assert_allclose(out[active], spoken[active] * 0.3, atol=1)
        np.testing.assert_array_equal(out[320 * OUT_FRAME :], spoken[320 * OUT_FRAME :])
        delay = (elapsed["onset"] - elapsed["near"]) * 1000
        self.assertGreaterEqual(delay, 0)
        self.assertLess(delay, 300)
        print(
            f"Adaptive mock headset: first voiced input to onset {delay:.1f} ms, full ASR and continuous 30% overlap"
        )

    @unittest.skipUnless(SAMPLE.is_file(), "needs recorded fixture")
    def test_observer_and_aec_get_same_playback_during_double_talk(self):
        # Run the device worker with a virtual 10 ms clock. A 90 ms acoustic
        # echo + secondary reflection use the *rendered* samples after ducking.
        observed = []
        clean = []
        expected = []
        onset = []

        def owner(kind, value):
            if kind == "onset":
                onset.append(len(observed))
                self.audio.duck(True)
            elif kind == "quiet":
                self.audio.duck(False)
            self.receive(kind, value)

        self.adaptive(owner, headphones=False, observer=lambda raw, ref: observed.append((raw, ref)))
        raw, spoken = self.recording()
        user = np.zeros(600 * FRAME)
        user[300 * FRAME : 560 * FRAME] = raw[: 260 * FRAME]
        echo = np.zeros(620 * FRAME)
        convert = _Downsample()
        self.audio.play(spoken[: 600 * OUT_FRAME].tobytes())
        device = self.audio._io
        device._adc.stamp = lambda *_: len(observed) * 0.01
        device._dac.stamp = lambda *_: len(observed) * 0.01 + 0.030

        def pump(_):
            while self.audio._queue:
                clean.append(self.audio._queue.popleft()[2])
            index = len(expected)
            if index == 600:
                self.audio.close()
                return
            start = index * FRAME
            segment = slice(start, start + FRAME)
            microphone = (user[segment] + echo[segment]).clip(-32768, 32767).astype("<i2").tobytes()
            out = bytearray(OUT_BYTES)
            device._render(out, OUT_FRAME, None, None)
            ref = convert.process(bytes(out))
            for offset, gain in [(12 * FRAME, 0.40), (12 * FRAME + 77, 0.12)]:
                echo[start + offset : start + offset + FRAME] += np.frombuffer(ref, dtype="<i2") * gain
            expected.append((microphone, ref))
            device._capture(microphone, FRAME, None, None)

        with patch.object(device._ready, "wait", side_effect=pump):
            device._process(SimpleNamespace(active=True), SimpleNamespace(active=True))
        self.assertEqual(len(observed), 600)
        self.assertTrue(all(pair == want for pair, want in zip(observed, expected, strict=True)))
        self.assertEqual(len(clean), 300)
        processed = np.frombuffer(b"".join(clean), dtype="<i2").astype(float)
        residual = np.linalg.norm(processed[: 3 * RATE]) / np.linalg.norm(echo[: 3 * RATE])
        self.assertLess(residual, 0.15)
        self.assertEqual(len(onset), 1)
        self.assertIn(("quiet", True), self.events)
        start = next(i for i, x in enumerate(user.reshape(-1, FRAME)) if np.mean(x * x) > 100**2)
        delay = (onset[0] - start) * 10
        self.assertTrue(0 <= delay <= 260)
        self.assertNotIn("error", [k for k, v in self.events])
        print(
            f"Adaptive simulated speaker: VAD {delay} ms, residual echo amplitude {residual:.1%}, 600 aligned packets"
        )

    def test_close_during_model_initialization_never_opens_device(self):
        started, release = threading.Event(), threading.Event()

        def load():
            started.set()
            release.wait(2)

        self.enterContext(patch.object(voice, "_load_model", side_effect=load))
        self.enterContext(patch.object(voice, "_Decoder"))
        self.audio.start()
        try:
            self.assertTrue(started.wait(1))
            self.assertFalse(self.events)
            self.audio.close()
            self.assertFalse(self.audio.wait_closed(0.02))
        finally:
            release.set()
        self.assertTrue(self.audio.wait_closed())
        self.assertFalse(self.events)
        self.mic.assert_not_called()
        self.speaker.assert_not_called()

    def test_model_error_sanitized_and_no_false_ready(self):
        self.enterContext(
            patch.object(voice, "_load_model", side_effect=RuntimeError("internal fixture"))
        )
        self.audio.start()
        self.wait(lambda: bool(self.events))
        self.assertTrue(self.audio.wait_closed())
        self.assertEqual([k for k, _ in self.events], ["error"])
        self.assertNotIn("internal fixture", self.events[0][1])
        self.mic.assert_not_called()

    def test_speaker_startup_error(self):
        self.mocks()
        self.speaker.side_effect = RuntimeError("device denied")
        self.audio.start()
        self.wait(lambda: any(k == "error" for k, _ in self.events))
        self.assertTrue(self.audio.wait_closed())
        self.assertNotIn(("listening", True), self.events)
        self.mic.assert_not_called()

    def test_mute_does_not_interrupt_recognition(self):
        decoder = self.mocks()
        decoder.feed.side_effect = [("partial", "第一段"), ("final", "完整一句")]
        self.opening()
        self.audio.play(ZERO * 20)
        self.assertTrue(self.audio.pending)
        self.tick()
        self.tick()
        self.wait(lambda: ("partial", "第一段") in self.events)
        self.assertIn(("speaking", True), self.events)
        self.audio.set_muted(True)
        self.assertFalse(self.audio.pending)
        self.audio.play(ZERO * 3)
        self.assertFalse(self.audio.pending)
        self.tick()
        self.tick()
        self.wait(lambda: ("final", "完整一句") in self.events)
        self.assertEqual(decoder.feed.call_count, 2)
        self.assertTrue(all(count.args == (SILENCE * 2,) for count in decoder.feed.call_args_list))
        self.audio.set_muted(False)
        self.audio.play(ZERO * 3)
        self.assertTrue(self.audio.pending)
        self.audio.stop_playback()
        self.assertFalse(self.audio.pending)
        self.audio.close()
        self.audio.close()
        self.assertEqual(self.events.count(("listening", False)), 1)

    def test_fast_onset_drops_stale_result_during_inference(self):
        decoder = self.mocks()
        entered, release = threading.Event(), threading.Event()

        def wait_for_decode(_):
            if not entered.is_set():
                entered.set()
                release.wait(2)
                return "final", "旧操作"
            return "partial", "新要求"

        decoder.feed.side_effect = wait_for_decode
        self.opening()
        self.tick()
        self.tick()
        try:
            self.assertTrue(entered.wait(1))
            self.audio._device("onset", True)
            self.assertIn(("onset", True), self.events)
        finally:
            release.set()
        self.tick()
        self.tick()
        self.wait(lambda: ("partial", "新要求") in self.events)
        self.assertNotIn(("final", "旧操作"), self.events)

    def test_stalled_decoder_fails_closed_without_splicing(self):
        decoder = self.mocks()
        entered, release = threading.Event(), threading.Event()

        def block(_):
            entered.set()
            release.wait(2)
            return "final", "迟到"

        decoder.feed.side_effect = block
        self.opening()
        self.audio._device("pcm", SILENCE * 2)
        try:
            self.assertTrue(entered.wait(1))
            for _ in range(_LIMIT + 1):
                self.audio._device("pcm", SILENCE * 2)
            self.assertIn(("listening", False), self.events)
            self.assertFalse(self.audio._queue)
            self.assertTrue(any(k == "error" and "积压" in v for k, v in self.events))
        finally:
            release.set()
        self.assertTrue(self.audio.wait_closed())
        self.assertNotIn(("final", "迟到"), self.events)
        self.assertEqual(decoder.feed.call_count, 1)

    def test_disconnected_input_stops_once(self):
        self.mocks()
        self.opening()
        self.mic.return_value.__enter__.return_value.active = False
        self.tick()
        self.wait(lambda: ("listening", False) in self.events)
        self.assertTrue(self.audio.wait_closed())
        self.assertEqual([k for k, _ in self.events].count("error"), 1)
        self.assertFalse(self.audio.pending)
        self.assertEqual(self.events.count(("listening", False)), 1)

    @unittest.skipUnless(SAMPLE.exists() and voice.model_path().is_dir(), "needs recorded ASR fixture")
    def test_real_decoder_with_local_recording_and_mock_devices(self):
        with wave.open(str(SAMPLE)) as source:
            self.assertEqual(
                (source.getnchannels(), source.getframerate(), source.getsampwidth()), (1, RATE, 2)
            )
            data = source.readframes(source.getnframes()) + SILENCE * 180
        self.opening()
        self.audio.play(ZERO * 250)
        end = time.monotonic()
        for i in range(0, len(data), FRAME_BYTES):
            self.tick(data[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0"))
            end += 0.010
            time.sleep(max(0.0, end - time.monotonic()))
        self.wait(lambda: sum(k == "final" for k, _ in self.events) >= 2)
        words = [v for k, v in self.events if k == "final"]
        self.assertIn("MONDAY", words[0])
        self.assertIn("星期三", words[-1])
        stages = [k for k, _ in self.events]
        self.assertLess(stages.index("onset"), stages.index("partial"))
        self.assertLess(stages.index("quiet"), stages.index("final"))
        self.assertNotIn("error", stages)
