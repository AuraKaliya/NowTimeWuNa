"""只向虚拟麦克风注入数据，拒绝打开任意播放设备。"""

from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nowtime.adapters.audio.duplex import FRAME, RATE, SILENCE
from nowtime.adapters.audio.pcm import NativeAudio


class MicrophoneTests(TestCase):
    def setUp(self):
        self.input = self.enterContext(patch("sounddevice.RawInputStream"))
        self.output = self.enterContext(patch("sounddevice.RawOutputStream", side_effect=AssertionError))
        self.mic = self.input.return_value.__enter__.return_value
        self.mic.active = True
        self.started, self.packet, self.failed = Event(), Event(), Event()
        self.events = []
        self.audio = NativeAudio(self.receive)

    def receive(self, kind, value):
        self.events.append((kind, value))
        if kind == "listening" and value:
            self.started.set()
        if kind == "pcm":
            self.packet.set()
        if kind == "error":
            self.failed.set()

    def open(self):
        self.audio.start()
        self.audio.start()
        self.assertTrue(self.started.wait(2))
        self.input.assert_called_once()
        args = self.input.call_args.kwargs
        self.assertEqual((args["samplerate"], args["blocksize"], args["channels"]), (RATE, FRAME, 1))
        return args["callback"]

    def tearDown(self):
        self.audio.close()
        self.assertTrue(self.audio.wait_closed())
        self.output.assert_not_called()

    def test_only_mic_and_input_packet_clock(self):
        push = self.open()
        push(SILENCE, FRAME, None, None)
        self.assertFalse(self.packet.wait(.02))
        push(SILENCE, FRAME, None, None)
        self.assertTrue(self.packet.wait(1))
        self.audio.close()
        self.assertTrue(self.audio.wait_closed())
        push(SILENCE, FRAME, None, None)
        self.assertEqual(self.events, [("listening", True), ("pcm", SILENCE * 2), ("listening", False)])
        self.input.return_value.__exit__.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.audio.start()

    def test_gap_stops_instead_of_splicing(self):
        push = self.open()
        push(SILENCE, FRAME, None, None)
        push(SILENCE, FRAME, None, SimpleNamespace(input_overflow=True))
        self.assertTrue(self.failed.wait(2))
        self.assertTrue(self.audio.wait_closed())
        self.assertFalse(self.packet.is_set())

    def test_wrong_block_cannot_be_a_command(self):
        push = self.open()
        push(SILENCE[:-2], FRAME, None, None)
        self.assertTrue(self.failed.wait(2))
        self.assertFalse(self.packet.is_set())

    def test_unavailable_device_does_not_disclose_driver_details(self):
        self.input.side_effect = RuntimeError("driver-private")
        self.audio.start()
        self.assertTrue(self.failed.wait(2))
        self.assertNotIn("driver-private", str(self.events))
        self.assertFalse(self.started.is_set())

    def test_close_before_start(self):
        self.audio.close()
        with self.assertRaises(RuntimeError):
            self.audio.start()
        self.input.assert_not_called()
