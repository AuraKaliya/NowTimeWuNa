"""These checks never open a real microphone or speaker."""

from tests.support.paths import PROJECT_ROOT
import unittest
import wave
from unittest.mock import Mock, patch

from nowtime.adapters.audio import voice, streaming_asr


class VoiceTests(unittest.TestCase):
    def test_reopening_rejects_late_results_and_releases_both_streams(self):
        events = []
        mic = streaming_asr.Voice(lambda *event: events.append(event))
        with patch("nowtime.adapters.audio.streaming_asr.DeepAudio") as make:
            first, second = Mock(), Mock()
            first.wait_closed.return_value = False
            make.side_effect = [first, second]
            mic.listen(True)
            mic.listen(True)
            receive = make.call_args.args[0]
            mic.listen(False)
            mic.listen(True)
            receive("error", "已过期")
            receive("final", "旧指令")
            make.call_args.args[0]("partial", "新指令")
            self.assertEqual(events, [("partial", "新指令")])
            self.assertTrue(mic.capturing)
            mic.close()
            first.wait_closed.return_value = True
            self.assertTrue(mic.wait_closed())
            first.close.assert_called_once()
            second.close.assert_called_once()
            self.assertFalse(mic.capturing)

    def test_input_error_can_restart_without_playback(self):
        events = []
        with patch("nowtime.adapters.audio.streaming_asr.DeepAudio") as make:
            mic = streaming_asr.Voice(lambda *event: events.append(event))
            mic.listen(True)
            make.call_args.args[0]("error", "采集失败")
            self.assertFalse(mic.capturing)
            mic.listen(True)
            self.assertEqual(make.call_count, 2)
            self.assertEqual(events, [("error", "采集失败")])
            mic.close()
            self.assertFalse(hasattr(mic, "say"))

    def test_decoder_partial_and_final(self):
        model = Mock()
        model.is_ready.side_effect = [True, True, False] * 4
        model.is_endpoint.side_effect = [False, False, True, True]
        model.get_result.side_effect = ["你", "你", " 你好 ", ""]
        decoder = voice._Decoder(model, 48000)
        self.assertEqual(decoder.feed(bytes(16)), ("partial", "你"))
        self.assertIsNone(decoder.feed(bytes(16)))
        self.assertEqual(decoder.feed(bytes(16)), ("final", "你好"))
        self.assertIsNone(decoder.feed(bytes(16)))
        self.assertEqual(model.reset.call_count, 2)

    @unittest.skipUnless(voice.model_path().is_dir(), "run tools/install_voice.ps1 first")
    def test_offline_asr(self):
        model = voice._load_model()
        decoder = voice._Decoder(model, 16000)
        for _ in range(60):
            self.assertIsNone(decoder.feed(bytes(1600)))

        sample = PROJECT_ROOT / "build" / "voice-asr-test.wav"
        if sample.is_file():
            with wave.open(str(sample)) as f:
                self.assertEqual(f.getparams()[:3], (1, 2, 16000))
                raw = f.readframes(f.getnframes()) + bytes(16000 * 5)
            decoder.reset()
            results = [decoder.feed(raw[i : i + 1600]) for i in range(0, len(raw), 1600)]
            self.assertTrue(any(r and r[0] == "partial" for r in results))
            finals = "".join(r[1] for r in results if r and r[0] == "final")
            self.assertIn("MONDAY", finals)
            self.assertIn("星期三", finals)


if __name__ == "__main__":
    unittest.main()
