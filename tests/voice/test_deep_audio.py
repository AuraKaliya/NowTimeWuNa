"""Local-only duplex path. All device interfaces are replaced before construction."""

from tests.support.paths import PROJECT_ROOT
import threading
import time
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch


from nowtime.adapters.audio import voice
from nowtime.adapters.audio.streaming_asr import _LIMIT, DeepAudio
from nowtime.adapters.audio.duplex import FRAME, FRAME_BYTES, RATE, SILENCE

SAMPLE = PROJECT_ROOT / "build" / "voice-asr-test.wav"


class DeepAudioTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.cv = threading.Condition()
        self.mic = self.enterContext(patch("sounddevice.RawInputStream"))
        self.speaker = self.enterContext(patch("sounddevice.RawOutputStream"))
        for device in self.mic, self.speaker:
            device.return_value.__enter__.return_value.active = True
        self.audio = DeepAudio(self.receive)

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
        self.speaker.assert_not_called()
        self.record = self.mic.call_args.kwargs["callback"]

    def tick(self, pcm=SILENCE):
        self.record(pcm, FRAME, None, None)

    def mocks(self):
        self.enterContext(patch.object(voice, "_load_model"))
        decoder = self.enterContext(patch.object(voice, "_Decoder")).return_value
        decoder.feed.return_value = None
        return decoder

    def test_observer_receives_only_current_microphone_packets(self):
        observed = []
        decoder = self.mocks()
        self.audio = DeepAudio(self.receive, observer=observed.append)
        self.opening()
        self.tick()
        self.tick()
        self.wait(lambda: bool(observed))
        self.audio.close()
        self.assertEqual(observed, [SILENCE * 2])
        self.assertFalse(hasattr(self.audio, "play"))

    def test_input_only_close_discards_pending_transcript_and_late_callback(self):
        decoder = self.mocks()
        entered, release = threading.Event(), threading.Event()

        def blocked(_):
            entered.set()
            release.wait(3)
            return "final", "迟到"

        decoder.feed.side_effect = blocked
        self.opening()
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
        self.opening()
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
        self.speaker.assert_not_called()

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

    def test_final_coverage_uses_the_onset_in_pcm_samples(self):
        """只标记起声后产生的词元，解码完成时刻和文本长度不作为依据。"""
        decoder = self.mocks()
        self.opening()
        for number, covered in enumerate((False, True), 1):
            self.audio._device("onset", True)
            decoder.final_token_sample = (number - 1) * 320 + int(covered) * 160
            decoder.feed.return_value = ("final", "一段文字")
            self.audio._device("pcm", SILENCE * 2)
            self.wait(lambda: len([1 for k, _ in self.events if k == "final"]) >= number)
            text = [value for k, value in self.events if k == "final"][-1]
            self.assertEqual(text, "一段文字")
            self.assertIs(text.covers_onset, covered)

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
        self.assertEqual(self.events.count(("listening", False)), 1)

    @unittest.skipUnless(SAMPLE.exists() and voice.model_path().is_dir(), "needs recorded ASR fixture")
    def test_real_decoder_with_local_recording_and_mock_devices(self):
        with wave.open(str(SAMPLE)) as source:
            self.assertEqual(
                (source.getnchannels(), source.getframerate(), source.getsampwidth()), (1, RATE, 2)
            )
            data = source.readframes(source.getnframes()) + SILENCE * 180
        self.opening()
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
