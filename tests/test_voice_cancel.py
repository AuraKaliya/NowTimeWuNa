"""Exercise the worker/Qt cancellation boundary without widgets, audio or a model."""

from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from nowtime.controller import Companion
from nowtime.deep_link import Decision, DeepRoom, VoiceTurns
from nowtime.realtime import ActionFence


def owner():
    c = Mock(
        stop=Event(),
        busy=True,
        working=False,
        pending=None,
        closing=False,
        near=False,
        muted_turn=False,
        narrating=False,
        deep=None,
        generation=11,
        mic_epoch=5,
        voice_turns=VoiceTurns(),
        want_audio=True,
        action_fence=ActionFence(),
    )
    c.native.call = None
    c.cfg.headphones = True
    c.cfg.read_aloud = True
    return c


class VoiceCancellation(TestCase):
    def test_asr_stops_before_gui_dispatch(self):
        for kind, value in (("partial", "暂"), ("final", "暂停"), ("final", "星期三")):
            with self.subTest(kind=kind, words=value):
                c = owner()
                c.audio.emit.side_effect = lambda *_, cancel=c.stop: self.assertTrue(cancel.is_set())
                Companion.receive_audio(c, kind, value)
                self.assertTrue(c.stop.is_set())
                c.on_audio.assert_not_called()
                Companion.checked_audio(c, *c.audio.emit.call_args.args)
                c.on_audio.assert_called_once_with(kind, value)

    def test_ignore_neutral_input_and_disarmed_mic(self):
        for armed, kind, value in (
            (False, "partial", "暂"),
            (False, "final", "暂停"),
            (True, "quiet", True),
            (True, "final", ""),
            (True, "level", 0.3),
        ):
            with self.subTest(kind=kind, armed=armed):
                c = owner()
                c.want_audio = armed
                Companion.receive_audio(c, kind, value)
                self.assertFalse(c.stop.is_set())
                c.voice.stop.assert_not_called()

    def test_expired_mic_event_cannot_reach_new_round(self):
        c = owner()
        Companion.receive_audio(c, "final", "改成星期一")
        self.assertTrue(c.stop.is_set())
        c.stop = Event()
        Companion.listen(c, False)
        Companion.listen(c, True)
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        self.assertFalse(c.stop.is_set())
        c.on_audio.assert_not_called()
        Companion.receive_audio(c, "final", "星期三")
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_once_with("final", "星期三")

    def test_manual_override_drops_queued_and_late_words(self):
        c = owner()
        c.supersede_voice = lambda: Companion.supersede_voice(c)
        Companion.receive_audio(c, "partial", "更改")
        old = c.audio.emit.call_args.args
        Companion.input(c, "显示行号")
        c.stop = Event()
        Companion.checked_audio(c, *old)
        c.on_audio.assert_not_called()
        c.audio.emit.reset_mock()
        Companion.receive_audio(c, "final", "更改设置")
        self.assertFalse(c.stop.is_set())
        c.audio.emit.assert_not_called()
        Companion.receive_audio(c, "final", "暂停")
        self.assertTrue(c.stop.is_set())
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_once_with("final", "暂停")

    def test_onset_cancellation_keeps_that_utterances_final(self):
        c = owner()
        Companion.receive_audio(c, "onset", True)
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.generation += 1
        Companion.receive_audio(c, "final", "星期三")
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_with("final", "星期三")

    def test_idle_listening_does_not_cancel(self):
        c = owner()
        c.busy = False
        Companion.receive_audio(c, "final", "你好")
        self.assertFalse(c.stop.is_set())
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_once_with("final", "你好")


class DeepCancellation(TestCase):
    def setUp(self):
        for target in (
            "nowtime.floor.QTimer",
            "nowtime.floor.TurnAudio",
            "nowtime.deep_link.QTimer",
            "nowtime.deep_link.DeepAudio",
            "nowtime.deep_link.DeepSpeaker",
        ):
            self.enterContext(patch(target))
        self.c = owner()
        self.options = SimpleNamespace(
            operate=True, adaptive=True, early=False, fast=False, deep="stella", text_reply=False
        )
        self.room = self.c.deep = DeepRoom(self.c, Mock(options=self.options))
        self.addCleanup(self.room.close)
        self.room.speaker.pending = False
        self.room.io.pending = True
        # Explicitly drain the same signal packets a delayed Qt event loop would receive.
        self.events = []
        self.room.signal.disconnect(self.room.accept)
        self.room.signal.connect(lambda *args: self.events.append(args), Qt.DirectConnection)

    def deliver(self):
        while self.events:
            self.room.accept(*self.events.pop(0))

    def test_manual_stop_retires_pending_final(self):
        self.c.supersede_voice.side_effect = self.room.supersede_voice
        self.room.hear("onset", True)
        self.room.hear("final", "勾选显示行号")
        Companion.manual_hold(self.c)
        self.deliver()
        self.c.direct.assert_not_called()

    def test_queued_final_never_launches_analysis_over_a_later_onset(self):
        self.room.text_reply = True
        self.options.operate = False
        self.room.io.pending = False
        self.room.hear("onset", True)
        self.room.hear("final", "后台分析第一段")
        self.room.hear("onset", True)
        self.deliver()
        self.c.direct.assert_not_called()
        self.room.hear("final", "新指令")
        self.deliver()
        self.c.direct.assert_called_once_with("新指令")

    def test_readonly_analysis_held_after_resume_and_another_pause(self):
        self.c.busy = self.options.operate = False
        self.room.text_reply = True
        self.room.io.pending = False
        self.room.floor.detector.last = None
        for kind, value in [
            ("onset", True),
            ("partial", "后台分析第一段"),
            ("quiet", True),
            ("onset", True),
            ("quiet", True),
            ("final", "后台分析第一段"),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_not_called()
        self.assertEqual(self.room.prefix, "后台分析第一段")

    def test_resume_then_revised_final_is_not_authorization(self):
        self.c.busy = False
        self.room.io.pending = False
        self.room.floor.detector.last = None
        for kind, value in [
            ("onset", True),
            ("partial", "勾选显示行"),
            ("quiet", True),
            ("onset", True),
            ("quiet", True),
            ("final", "勾选显示行号"),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_not_called()
        self.assertEqual(self.room.prefix, "勾选显示行号")
        self.room.rest.start.assert_called_with(1650)
        self.room.hear("final", "停止")
        self.deliver()
        self.c.direct.assert_called_once_with("停止")

    def test_resume_then_previous_partial_gets_an_extra_character(self):
        self.c.busy = False
        self.room.io.pending = False
        self.room.floor.detector.last = None
        for kind, value in [
            ("onset", True),
            ("partial", "勾选自动换"),
            ("quiet", True),
            ("onset", True),
            ("partial", "勾选自动换行"),
            ("final", "勾选自动换行"),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_not_called()
        self.assertEqual(self.room.prefix, "勾选自动换行")

    def test_missing_onset_revokes_current_and_uncommitted_work_before_dispatch(self):
        r = self.room
        for state in ("busy", "working", "pending"):
            for kind, value in (("partial", "暂"), ("final", "暂停")):
                with self.subTest(state=state, kind=kind):
                    self.c.busy = state == "busy"
                    self.c.working = state == "working"
                    self.c.pending = object() if state == "pending" else None
                    r.cut.clear()
                    self.c.stop.clear()
                    r.speaker.stop.reset_mock()
                    r.io.stop_playback.reset_mock()
                    r.preview = Decision("旧提议")
                    r.hear(kind, value)
                    self.assertTrue(self.c.stop.is_set())
                    self.assertTrue(r.preview.stop.is_set())
                    self.assertTrue(r.cut.is_set())
                    r.speaker.stop.assert_called_once()
                    r.io.stop_playback.assert_called_once()
                    self.c.direct.assert_not_called()

    def test_weak_command_dispatches_final_only(self):
        self.room.hear("partial", "星")
        self.deliver()
        self.c.direct.assert_not_called()
        self.room.hear("final", "星期三")
        self.deliver()
        self.c.direct.assert_called_once_with("星期三")

    def test_replaced_or_closed_room_cannot_stop_new_command(self):
        r = self.room
        self.c.deep = Mock()
        r.hear("partial", "暂停")
        r.hear("final", "暂停")
        self.deliver()
        self.assertFalse(self.c.stop.is_set())
        self.c.direct.assert_not_called()
        self.c.hold.assert_not_called()
        self.c.deep = r
        r.closed.set()
        r.hear("final", "暂停")
        self.assertFalse(self.c.stop.is_set())
        self.assertFalse(self.events)

    def test_typed_override_retires_old_asr_until_a_new_utterance(self):
        r = self.room
        r.hear("partial", "改成")
        self.deliver()
        r.supersede_voice()
        self.c.stop = Event()
        r.cut.clear()
        self.c.hold.reset_mock()
        r.hear("partial", "改成星期一")
        r.hear("final", "改成星期一")
        self.deliver()
        self.assertFalse(self.c.stop.is_set())
        self.c.direct.assert_not_called()
        self.c.hold.assert_not_called()
        r.hear("onset", True)
        self.assertTrue(self.c.stop.is_set())
        self.deliver()
        r.hear("final", "星期三")
        self.deliver()
        self.c.direct.assert_called_once_with("星期三")

    def test_overridden_speech_never_reaches_gui_after_typing(self):
        r = self.room
        r.hear("partial", "改成")
        r.hear("final", "改成星期一")
        r.supersede_voice()
        self.c.stop = Event()
        r.cut.clear()
        self.deliver()
        self.assertFalse(self.c.stop.is_set())
        self.c.direct.assert_not_called()
        self.c.hold.assert_not_called()
        r.hear("final", "星期三")
        self.deliver()
        self.assertTrue(self.c.stop.is_set())
        self.c.direct.assert_called_once_with("星期三")

    def test_queued_edge_and_its_late_final_retired_by_typed_override(self):
        r = self.room
        r.hear("onset", True)
        r.supersede_voice()
        self.c.stop = Event()
        self.deliver()
        r.hear("final", "重新打开")
        self.deliver()
        self.assertFalse(self.c.stop.is_set())
        self.c.direct.assert_not_called()
        self.c.hold.assert_not_called()
        r.hear("onset", True)
        self.deliver()
        self.c.generation += 1
        r.hear("final", "星期三")
        self.deliver()
        self.assertTrue(self.c.stop.is_set())
        self.c.direct.assert_called_once_with("星期三")

    def test_readonly_backchannel_keeps_playback(self):
        r = self.room
        self.options.operate = False
        r.hear("onset", True)
        self.deliver()
        r.io.duck.assert_called_once_with(True)
        r.hear("partial", "对")
        r.hear("quiet", True)
        r.hear("final", "对")
        self.deliver()
        self.assertEqual(r.floor.kept, 1)
        self.assertFalse(self.c.stop.is_set())
        self.c.direct.assert_not_called()
        self.c.hold.assert_not_called()
        r.io.stop_playback.assert_not_called()

    def test_readonly_partial_has_no_forced_worker_cancellation(self):
        r = self.room
        self.options.operate = False
        r.hear("partial", "你好")
        self.assertFalse(self.c.stop.is_set())
        self.assertFalse(r.cut.is_set())
        r.hear("final", "你好")
        self.deliver()
        self.c.direct.assert_called_once_with("你好")

    def test_task_with_pending_permission_never_waits_for_backchannel(self):
        r = self.room
        self.c.pending = object()
        r.hear("onset", True)
        self.assertTrue(self.c.stop.is_set())
        self.deliver()
        r.hear("final", "对")
        self.deliver()
        self.assertEqual(r.floor.muted_steps, 1)
        self.c.direct.assert_not_called()
        r.io.duck.assert_not_called()
