"""These checks never open a real microphone or speaker."""

from tests.support.paths import PROJECT_ROOT
import os
import struct
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from nowtime.adapters.audio import voice


class VoiceTests(unittest.TestCase):
    def make_voice(self):
        events = []
        self.states = []
        self.event = threading.Event()

        def on_event(kind, value):
            self.states.append((kind, value, self.voice.pending, self.voice.capturing))
            events.append((kind, value))
            self.event.set()

        self.events = events
        self.voice = voice.Voice(on_event)
        self.addCleanup(self.shutdown)
        return self.voice

    def shutdown(self):
        self.voice.close()
        self.assertTrue(self.voice.wait_closed(3))

    def expect(self, kind, value):
        for _ in range(30):
            self.event.clear()
            if (kind, value) in self.events:
                return
            self.event.wait(0.1)
        self.fail(f"missing {kind} {value!r} in {self.events}")

    def test_mouth_uses_actual_intensity(self):
        self.assertEqual(voice._mouth_level(bytes(20)), 0.0)
        self.assertAlmostEqual(voice._mouth_level(struct.pack("<hh", 1860, -1860)), 0.5)
        self.assertEqual(voice._mouth_level(struct.pack("<h", -32768)), 1.0)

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

    @patch("nowtime.adapters.audio.voice._Narrator")
    @patch("sounddevice.RawOutputStream")
    def test_stop_mid_playback_then_resume(self, output, narrator):
        v = self.make_voice()
        narrator.return_value.render.return_value = bytes(10000)
        stream = output.return_value
        started, replayed = threading.Event(), threading.Event()

        def start_output():
            args = output.call_args.kwargs
            args["callback"](bytearray(voice.FRAME_BYTES), voice.FRAME, None, None)
            if started.is_set():
                replayed.set()
                args["finished_callback"]()
            started.set()
            return stream

        stream.__enter__.side_effect = start_output
        v.say("第一句")
        v.say("这句应该被取消")
        self.assertTrue(started.wait(3))
        self.assertTrue(v.pending)
        v.stop()
        self.assertFalse(v.pending)
        v.say("新回复")
        self.assertTrue(replayed.wait(2))
        calls = [c.args[0] for c in narrator.return_value.render.call_args_list]
        self.assertEqual(calls, ["第一句", "新回复"])
        stream.abort.assert_called_once()
        self.assertIn(("level", 0.0), self.events)
        self.assertEqual(len(v._reference.frames), 2)

    @patch("nowtime.adapters.audio.voice._Narrator")
    @patch("nowtime.adapters.audio.voice._play")
    def test_stop_during_synthesis_never_plays_cancelled_speech(self, play, narrator):
        v = self.make_voice()
        started, resume = threading.Event(), threading.Event()

        def render(text):
            started.set()
            resume.wait(2)
            return text.encode()

        narrator.return_value.render.side_effect = render
        v.say("old")
        self.assertTrue(started.wait(3))
        self.assertTrue(v.pending)
        v.say("pending")
        v.stop()
        self.assertFalse(v.pending)
        v.say("new")
        self.assertTrue(v.pending)
        resume.set()
        self.expect("speaking", False)
        self.assertEqual([call.args[0] for call in play.call_args_list], [b"new"])
        self.assertIn(("speaking", False, False, False), self.states)

    @patch("nowtime.adapters.audio.voice._Narrator")
    @patch("nowtime.adapters.audio.voice._play")
    def test_com_failure_and_following_turn(self, play, narrator):
        v = self.make_voice()
        com = Mock()
        com.CoInitialize.side_effect = [RuntimeError("COM 未就绪"), None]
        narrator.return_value.render.return_value = bytes(4)
        with patch.dict("sys.modules", {"pythoncom": com}):
            v.say("未读" * 65)
            self.expect("error", "朗读不可用，COM 未就绪")
            self.assertFalse(v.pending)
            v.say("第二轮")
            self.expect("speaking", False)
            self.shutdown()
        self.assertEqual(com.CoInitialize.call_count, 2)
        com.CoUninitialize.assert_called_once()
        narrator.return_value.render.assert_called_once_with("第二轮")
        play.assert_called_once()

    @patch("nowtime.adapters.audio.voice._Narrator")
    @patch("nowtime.adapters.audio.voice._play")
    def test_pending_includes_next_sentence_and_is_cleared_on_failure(self, play, narrator):
        v = self.make_voice()
        play.side_effect = [None, RuntimeError("设备断开")]
        narrator.return_value.render.return_value = bytes(4)
        v.say("十" * 240)  # Three chunks. The third must be discarded on error.
        self.expect("error", "朗读不可用，设备断开")
        self.shutdown()
        self.assertEqual(play.call_count, 2)
        states = [pending for k, val, pending, _ in self.states if k == "speaking" and not val]
        self.assertEqual(states, [True, False])
        self.assertFalse(v.pending)

    @patch("nowtime.adapters.audio.voice._load_model")
    def test_stale_input_error_does_not_stop_reopened_microphone(self, load):
        started = threading.Event()
        resume = threading.Event()

        def stalled_load():
            started.set()
            resume.wait(2)
            raise RuntimeError("旧设备")

        load.side_effect = stalled_load
        v = self.make_voice()
        v.listen(True)
        self.assertTrue(started.wait(2))
        self.assertTrue(v.capturing)
        v.listen(False)
        self.assertFalse(v.capturing)
        load.side_effect = RuntimeError("新设备")
        v.listen(True)
        self.assertTrue(v.capturing)
        resume.set()
        self.expect("listening", False)
        self.assertEqual([val for k, val in self.events if k == "error"], ["语音输入不可用，新设备"])
        self.assertFalse(v.capturing)
        self.assertIn(("error", "语音输入不可用，新设备", False, False), self.states)

    @patch("sounddevice.RawInputStream")
    @patch("nowtime.adapters.audio.voice._Decoder")
    @patch("nowtime.adapters.audio.voice._load_model")
    def test_microphone_never_pauses_during_playback(self, load, decoder, stream):
        decoder.return_value.feed.side_effect = [("partial", "停"), ("final", "停下")]
        stream.return_value = MagicMock()
        v = self.make_voice()
        load.assert_not_called()
        v.listen(True)
        self.expect("listening", True)
        callback = stream.call_args.kwargs["callback"]
        v._reference.push(0, voice.SILENCE)
        callback(voice.SILENCE, voice.FRAME, None, None)
        self.expect("partial", "停")
        v.set_barge_in(True)
        callback(voice.SILENCE, voice.FRAME, None, None)
        self.expect("final", "停下")
        v.listen(False)
        self.expect("listening", False)
        self.assertEqual(decoder.return_value.feed.call_count, 2)
        decoder.return_value.reset.assert_not_called()

    @patch("nowtime.adapters.audio.voice._load_model", side_effect=RuntimeError("模型缺失"))
    def test_error_stops_input_without_retry_loop(self, load):
        v = self.make_voice()
        v.listen(True)
        self.expect("listening", False)
        self.assertTrue(any(k == "error" and "模型缺失" in t for k, t in self.events))
        load.assert_called_once()

    def test_empty_narration_does_not_speak(self):
        """空白旁白不调用合成，正常文本仍使用内存流和纯文本标志。"""
        from unittest.mock import Mock

        engine = voice._Narrator.__new__(voice._Narrator)
        engine._voice, engine._dispatch = Mock(), Mock()
        engine._dispatch.return_value.GetData.return_value = b"pcm"
        self.assertEqual(engine.render("  "), b"")
        engine._voice.Speak.assert_not_called()
        self.assertEqual(engine.render("示例"), b"pcm")
        engine._voice.Speak.assert_called_once_with("示例", 16)

    @unittest.skipUnless(os.name == "nt", "Windows SAPI only")
    def test_sapi_memory_stream_configuration(self):
        engine = voice._Narrator()
        self.assertEqual(engine.render(""), b"")
        self.assertEqual(
            engine._voice.AudioOutputStream.Format.GetWaveFormatEx().SamplesPerSec, voice.RATE
        )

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
