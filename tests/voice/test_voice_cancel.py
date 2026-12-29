"""Exercise the worker/Qt cancellation boundary without widgets, audio or a model."""

from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.ui.controller import Companion
from nowtime.application.modes.duplex import Decision, DeepRoom
from nowtime.application.conversation.listening import VoiceTurns
from nowtime.application.session import ActionFence


def owner():
    c = Mock(
        stop=Event(),
        busy=True,
        working=False,
        pending=None,
        closing=False,
        near=False,
        deep=None,
        generation=11,
        mic_epoch=5,
        voice_turns=VoiceTurns(),
        want_audio=True,
        action_fence=ActionFence(),
    )
    c.native.call = None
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
        Companion.submit(c, "显示行号")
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

    def test_duplicate_final_without_new_input_cannot_stop_the_new_turn(self):
        """同次定稿重投不再打断。新起声仍允许用户原样重复。"""
        c = owner()
        Companion.receive_audio(c, "onset", True)
        Companion.receive_audio(c, "final", "改成第三张")
        c.stop = Event()
        c.audio.emit.reset_mock()
        Companion.receive_audio(c, "final", "改成第三张")
        self.assertFalse(c.stop.is_set())
        c.audio.emit.assert_not_called()
        Companion.receive_audio(c, "onset", True)
        Companion.receive_audio(c, "final", "改成第三张")
        self.assertTrue(c.stop.is_set())
        self.assertEqual(c.audio.emit.call_args.args[1:], ("final", "改成第三张"))

    def test_repeated_weak_final_or_emergency_stop_can_still_interrupt(self):
        """弱声未触发起声时仍可重说。停止消息总是优先。"""
        turns = VoiceTurns()
        with patch("nowtime.application.conversation.listening.monotonic", side_effect=[1, 2, 3, 3.01]):
            for value in ("继续", "继续", "暂停", "暂停"):
                self.assertEqual(turns.stamp("final", value), turns.epoch)

    def test_onset_cancellation_keeps_that_utterances_final(self):
        c = owner()
        Companion.receive_audio(c, "onset", True)
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.generation += 1
        Companion.receive_audio(c, "final", "星期三")
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_with("final", "星期三")

    def test_late_final_queued_before_new_onset_is_retired(self):
        c = owner()
        Companion.receive_audio(c, "final", "开启面板")
        previous = c.audio.emit.call_args.args
        Companion.receive_audio(c, "onset", True)
        Companion.checked_audio(c, *previous)
        c.on_audio.assert_not_called()
        Companion.checked_audio(c, *c.audio.emit.call_args.args)
        c.on_audio.assert_called_once_with("onset", True)

    def test_primary_route_defers_previous_final_until_correction_arrives(self):
        c = owner()
        c.modal = None
        c.listening, c.busy = True, False
        for kind, value in (("onset", True), ("partial", "把它移到草稿"), ("quiet", True),
                            ("onset", True), ("final", "把它移到草稿")):
            Companion.on_audio(c, kind, value)
        c.direct.assert_not_called()
        Companion.on_audio(c, "partial", "等等")
        Companion.on_audio(c, "final", "等等，只看一下，别移动")
        c.direct.assert_called_once_with("把它移到草稿 等等，只看一下，别移动")

    def test_device_error_preempts_steps_before_qt_and_does_not_cancel_a_new_session(self):
        c = owner()
        Companion.receive_audio(c, "error", "设备已断开")
        self.assertTrue(c.stop.is_set())
        c.want_audio = False
        c.stop = Event()
        Companion.receive_audio(c, "error", "迟到通知")
        self.assertFalse(c.stop.is_set())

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
            "nowtime.application.modes.duplex.QTimer",
            "nowtime.application.modes.duplex.DeepAudio",
        ):
            self.enterContext(patch(target))
        self.c = owner()
        self.options = SimpleNamespace(
            operate=True, autonomous=False, early=False, mic=True, local_only=True, provider=None, ocr=False
        )
        self.room = self.c.deep = DeepRoom(self.c, Mock(options=self.options))
        self.addCleanup(self.room.close)
        # Explicitly drain the same signal packets a delayed Qt event loop would receive.
        self.events = []
        self.room.signal.emit = lambda *args: self.events.append(args)

    @patch("nowtime.application.modes.duplex.QSignalBlocker")
    def test_manual_mute_and_reopen_keep_window_but_retire_old_speech(self, blocker):
        """窗口共享期间关麦清除已排队定稿，重开不接受旧设备的回调。"""
        c, room = self.c, self.room
        c.session = room.s
        c.session.source = object()
        old = room.io
        room.hear("onset", True)
        room.hear("final", "点击目录")
        Companion.listen(c, False)
        self.deliver()
        self.assertTrue(room.audio_off)
        old.close.assert_called_once()
        c.direct.assert_not_called()
        c.disarm.assert_not_called()
        self.assertFalse(room.closed.is_set())
        with patch("nowtime.application.modes.duplex.DeepAudio") as device:
            Companion.listen(c, True)
            device.return_value.start.assert_called_once()
            room.hear("final", "点击目录", source=old)
            self.assertFalse(self.events)
        c.session.source = None
        Companion.listen(c, False)
        c.disarm.assert_called_once()

    @patch("nowtime.application.modes.duplex.QSignalBlocker")
    def test_queued_device_error_cannot_mute_reopened_stream(self, blocker):
        """旧设备出错后先关麦重开，再派送已排队的故障。"""
        room, c = self.room, self.c
        c.session = room.s
        c.session.source = object()
        old = room.io
        room.hear("error", "旧设备故障", source=old)
        self.assertTrue(c.stop.is_set())
        Companion.listen(c, False)
        old.wait_closed.return_value = True
        c.stop = Event()
        with patch("nowtime.application.modes.duplex.DeepAudio") as stream:
            Companion.listen(c, True)
            self.deliver()
            stream.return_value.start.assert_called_once()
            stream.return_value.close.assert_not_called()
        self.assertFalse(room.audio_off)
        self.assertFalse(c.stop.is_set())

    @patch("nowtime.application.modes.duplex.QSignalBlocker")
    def test_keyboard_only_never_creates_audio_or_remote_service(self, blocker):
        """选择仅本机并保持关麦，连音频流和对话连接都不构造。"""
        self.options.mic = False
        with patch("nowtime.application.modes.duplex.DeepAudio") as device:
            room = DeepRoom(self.c, Mock(options=self.options))
            self.addCleanup(room.close)
            room.begin()
            device.assert_not_called()
            self.assertIsNone(room.channel)
            self.assertTrue(room.audio_off)
            room.close()
            room.join()

    def deliver(self):
        while self.events:
            self.room.accept(*self.events.pop(0))

    @patch("nowtime.application.modes.duplex.QSignalBlocker")
    def test_loss_keeps_authorized_view_and_requires_explicit_reopen(self, blocker):
        """丢失语音先阻断已排队的指令，保留屏幕和文字，旧设备释放后才允许手动重开。"""
        room, c = self.room, self.c
        room.s.source = object()
        room.hear("onset", True)
        room.hear("final", "切换显示")
        room.hear("error", "合成故障")
        self.assertTrue(c.stop.is_set())
        self.deliver()
        c.direct.assert_not_called()
        c.link.fail.assert_not_called()
        c.hold.assert_called_once()
        self.assertFalse(c.listening)
        self.assertFalse(room.closed.is_set())
        c.panel.mic.setChecked.assert_called_with(False)
        old = room.io
        old.wait_closed.return_value = False
        Companion.listen(c, True)
        self.assertTrue(room.audio_off)
        old.wait_closed.return_value = True
        with patch("nowtime.application.modes.duplex.DeepAudio") as create:
            Companion.listen(c, True)
            create.return_value.start.assert_called_once()
        self.assertFalse(room.audio_off)
        c.stop = Event()
        room.hear("error", "旧设备迟到", source=old)
        self.deliver()
        self.assertFalse(c.stop.is_set())

    def test_mic_only_loss_has_no_view_to_preserve(self):
        """仅麦克风模式下不可悄悄启用屏幕共享。"""
        self.room.s.source = None
        self.room.hear("error", "设备断开")
        self.deliver()
        self.c.link.fail.assert_called_once()

    def test_manual_stop_retires_pending_final(self):
        self.c.supersede_voice.side_effect = self.room.supersede_voice
        self.room.hear("onset", True)
        self.room.hear("final", "勾选显示行号")
        Companion.manual_hold(self.c)
        self.deliver()
        self.c.direct.assert_not_called()

    def test_queued_final_never_launches_analysis_over_a_later_onset(self):
        self.options.operate = False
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
        self.assertEqual(self.room.draft.prefix, "后台分析第一段")

    def test_untimed_continuation_requires_progress_in_the_new_phrase(self):
        """没有词元时间时，两次递进的短增量可补齐续句。"""
        self.c.busy = False
        for kind, value in [
            ("onset", True), ("partial", "整理第一组"), ("quiet", True), ("onset", True),
            ("partial", "整理第一组和"), ("partial", "整理第一组和二组"), ("quiet", True),
            ("final", "整理第一组和二组"),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_called_once_with("整理第一组和二组")

    def test_final_that_covers_the_last_onset_completes_a_short_continuation(self):
        """最后几个字和迟到的前半句长短可相同，以同一音频流上的时间为准。"""
        from nowtime.application.ports.audio import FinalText

        self.c.busy = False
        for kind, value in [
            ("onset", True), ("partial", "看右边的目录"), ("quiet", True), ("onset", True),
            ("partial", "看右边的目录等"), ("partial", "看右边的目录等一下"), ("quiet", True),
            ("final", FinalText("看右边的目录等一下", covers_onset=True)),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_called_once_with("看右边的目录等一下")
        self.assertFalse(self.room.draft.prefix)

    def test_onset_cannot_be_covered_by_a_late_revision_of_old_audio(self):
        """临时内容大幅重写不能证明最后一段音频已经被转成文字。"""
        from nowtime.application.ports.audio import FinalText

        self.c.busy = False
        for kind, value in [
            ("onset", True), ("partial", "选择"), ("quiet", True), ("onset", True),
            ("partial", "选择右侧刚打开的面板"), ("quiet", True),
            ("final", FinalText("选择右侧刚打开的面板", covers_onset=False)),
        ]:
            self.room.hear(kind, value)
            self.deliver()
        self.c.direct.assert_not_called()
        self.assertTrue(self.room.draft.prefix)
        self.room.hear("final", "暂停")
        self.deliver()
        self.c.direct.assert_called_once_with("暂停")

    def test_resume_then_revised_final_is_not_authorization(self):
        self.c.busy = False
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
        self.assertEqual(self.room.draft.prefix, "勾选显示行号")
        self.room.rest.start.assert_called_with(1650)
        self.room.hear("final", "停止")
        self.deliver()
        self.c.direct.assert_called_once_with("停止")

    def test_resume_then_previous_partial_gets_an_extra_character(self):
        self.c.busy = False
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
        self.assertEqual(self.room.draft.prefix, "勾选自动换行")

    def test_missing_onset_revokes_current_and_uncommitted_work_before_dispatch(self):
        r = self.room
        for state in ("busy", "working", "pending"):
            for kind, value in (("partial", "暂"), ("final", "暂停")):
                with self.subTest(state=state, kind=kind):
                    self.c.busy = state == "busy"
                    self.c.working = state == "working"
                    self.c.pending = object() if state == "pending" else None
                    self.c.stop.clear()
                    r.preview = Decision("旧提议")
                    r.hear(kind, value)
                    self.assertTrue(self.c.stop.is_set())
                    self.assertTrue(r.preview.stop.is_set())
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

    def test_readonly_partial_has_no_forced_worker_cancellation(self):
        r = self.room
        self.options.operate = False
        r.hear("partial", "你好")
        self.assertFalse(self.c.stop.is_set())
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
        self.c.hold.assert_called()
        self.c.execute.assert_not_called()
        self.c.approve.assert_not_called()
