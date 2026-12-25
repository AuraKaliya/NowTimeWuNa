"""Isolate turn-taking from physical devices, networks and GUI event scheduling."""

import unittest
from threading import Event
from time import monotonic
from unittest.mock import Mock, patch

from nowtime.application.modes.floor import Floor
from nowtime.application.session import ActionFence
from nowtime.adapters.audio.turn_audio import Cue


class OverlapPolicy(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("nowtime.application.modes.floor.QTimer"))
        self.enterContext(patch("nowtime.application.modes.floor.TurnAudio"))
        r = self.room = Mock(cut=Event(), closed=Event(), partial="")
        r.s.options.adaptive = True
        r.s.options.operate = False
        r.c = Mock(pending=None, working=False, busy=True, muted_turn=False, action_fence=ActionFence())
        r.c.cfg.read_aloud = True
        r.io.pending = True
        self.f = Floor(r)
        r.c.hold.side_effect = self.f.reset

    def test_unconditional_action_abort(self):
        r = self.room
        for flag in ("pending", "working", "busy", "barrier"):
            with self.subTest(flag=flag):
                r.s.options.operate = flag == "busy"
                r.c.pending = flag == "pending"
                r.c.working = flag == "working"
                if flag == "barrier":
                    r.c.action_fence.start()
                _, wait, _ = self.f.edge()
                self.assertFalse(wait)
                r.cut_now.assert_called_once()
                r.cut_now.reset_mock()
                r.io.duck.assert_not_called()

    def test_no_playback_does_not_filter_user_response(self):
        self.room.io.pending = False
        self.f.onset(self.f.edge())
        self.assertFalse(self.f.text("好的", True))

    def test_veto_even_after_backchannel(self):
        r = self.room
        self.f.onset(self.f.edge())
        r.io.duck.assert_called_once_with(True)
        self.assertTrue(self.f.text("嗯", False))
        self.assertFalse(self.f.text("嗯不对", False))
        r.cut_now.assert_called_once()
        self.assertFalse(self.f.waiting)

    def test_silent_noise_recovers_without_new_request(self):
        self.f.onset(self.f.edge())
        self.f.quiet()
        self.f._timeout()
        self.room.io.duck.assert_called_with(False)
        self.room.cut_now.assert_not_called()
        self.assertFalse(self.f.waiting)

    def test_acoustic_signal_requires_recent_playback_and_transcript(self):
        r = self.room
        self.f.onset(self.f.edge())
        self.f.started = monotonic() - 0.3

        def cue(when=0, paired=True, action="BARGE_IN"):
            return Cue(monotonic() - when, action, 0.1, 0.05, 0.95, 2.1, paired)

        self.f.acoustic(cue(action="BACKCHANNEL"))
        r.io.duck.assert_called_with(False)
        self.f.acoustic(cue())
        r.partial = "对"
        self.f.acoustic(cue())
        r.partial = "昨"
        self.f.acoustic(cue(1.0))
        self.f.acoustic(cue(paired=False))
        r.cut_now.assert_not_called()
        self.f.acoustic(cue())
        r.cut_now.assert_called_once()

    def test_repeated_cues_do_not_hide_future_commands(self):
        self.f.onset(self.f.edge())
        self.assertTrue(self.f.text("对", True))
        self.assertTrue(self.f.text("对", True))
        self.assertFalse(self.f.text("对了", False))
        self.room.io.pending = False
        self.f.onset(self.f.edge())
        self.assertFalse(self.f.text("对", True))
