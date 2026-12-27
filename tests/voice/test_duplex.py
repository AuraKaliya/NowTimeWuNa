"""在无播放设备时验证起声、停顿和可选的本机句尾判断。"""

from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from nowtime.adapters.audio import duplex, turn_audio


class ActivityTests(TestCase):
    def test_two_edges_and_complete_microphone_data(self):
        vad = duplex.SpeechActivity()
        block = np.full(duplex.FRAME, 1000, dtype="<i2")
        events = []
        with patch.object(vad, "ap") as ap, patch.object(vad, "vad") as detector:
            ap.process.side_effect = lambda x: x
            detector.process.return_value = 1.0
            for i, raw in enumerate([block.tobytes()] * 6 + [duplex.SILENCE] * 36 + [block.tobytes()] * 5):
                data, event = vad.process(raw)
                self.assertEqual(data, raw)
                if event:
                    events.append((i, event))
        self.assertEqual(events, [(2, "onset"), (37, "quiet"), (44, "onset")])

    def test_silence_is_forwarded_without_false_onset(self):
        vad = duplex.SpeechActivity()
        for _ in range(50):
            self.assertEqual(vad.process(duplex.SILENCE), (duplex.SILENCE, None))

    def test_no_eou_model_does_not_stop_recognition(self):
        worker = turn_audio.TurnAudio()
        with patch.object(turn_audio, "load_detector", side_effect=ValueError):
            worker.start()
            self.assertTrue(worker.wait_closed())
            worker(duplex.SILENCE * 2)
            self.assertIsNone(worker.last)
            self.assertFalse(worker.ready.is_set())

    def test_eou_consumes_only_mic_at_40ms(self):
        worker = turn_audio.TurnAudio()
        with patch.object(turn_audio, "load_detector") as create:
            net = create.return_value
            net.tick.return_value.p_complete = 0.75
            worker.start()
            try:
                self.assertTrue(worker.ready.wait(1))
                worker(duplex.SILENCE * 2)
                worker(duplex.SILENCE * 2)
                end = monotonic() + 1
                while worker.last is None and monotonic() < end:
                    sleep(0.005)
                self.assertEqual(worker.last.complete, 0.75)
                self.assertEqual(len(net.push_audio.call_args.args), 1)
                self.assertEqual(len(net.push_audio.call_args.args[0]), 640)
            finally:
                worker.close()
                self.assertTrue(worker.wait_closed())
