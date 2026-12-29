"""Keep preemptive responses tied to the user's final words and current scope."""

from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock

from nowtime.application import session as realtime
from nowtime.adapters.windows import watch
from nowtime.application.modes.duplex import Decision


class Decisions(TestCase):
    def setUp(self):
        self.event = realtime.ActionFence()
        self.frame = watch.Frame(6, monotonic(), True, None, "a", None, (0, 0, 130, 50), "A")
        self.job = Decision("显示行号", frame=self.frame)
        self.feed = Mock()
        self.feed.history.return_value = (self.frame,)
        self.feed.latest.return_value = replace(self.frame, version=7, changed=False)
        self.session = realtime.Session(
            realtime.Options(watch.Source(9, "A", 8), mic=True, local_only=True),
            Mock(),
            factory=lambda *_: self.feed,
        )

    def match(self):
        return self.job.matches(self.job.words, self.session, self.event)

    def test_autonomous_previews_are_not_committed(self):
        """预判命中也不能绕过定稿后的本机授权和完整动作重建。"""
        from nowtime.application.modes.duplex import DeepRoom

        room = Mock(preview=self.job, reserved=None)
        room.s.options.autonomous = True
        room.c.direct.side_effect = lambda text: self.assertIsNone(room.reserved)
        DeepRoom.commit(room, self.job.words)
        room.discard_preview.assert_called_once()
        room.c.direct.assert_called_once_with(self.job.words)

    def test_words_and_context(self):
        self.assertTrue(self.match())
        self.assertFalse(self.job.matches("显示行号吗", self.session, self.event))
        self.session.after = self.frame.created  # Windows can report two events on the same tick.
        self.assertFalse(self.match())
        self.session.close()
        self.assertFalse(self.match())

    def test_change_and_back_invalidates_early_result(self):
        self.feed.history.return_value = (self.frame, replace(self.frame, version=7, text="other"))
        self.feed.latest.return_value = replace(self.frame, version=8, changed=False)
        self.assertFalse(self.match())

    def test_frame_constraints(self):
        for options in (
            dict(title="B"),
            dict(text="b"),
            dict(rect=(1, 1, 130, 50)),
            dict(changed=True),
        ):
            with self.subTest(change=options):
                self.feed.latest.return_value = replace(self.frame, version=7, **options)
                self.assertFalse(self.match())
        self.feed.latest.return_value = None
        self.assertFalse(self.match())

    def test_fence_running_and_retired(self):
        self.event.start()
        self.assertFalse(self.match())
        self.event.finish()
        self.assertFalse(self.match())

    def test_cancel_or_timeout(self):
        self.job.when -= 3
        self.assertFalse(self.match())
        self.job.when = monotonic()
        self.job.stop.set()
        self.assertFalse(self.match())

    def test_early_analysis_is_read_only_and_requires_a_model(self):
        from nowtime.core.profiles import LOCAL_VISION

        with self.assertRaises(ValueError):
            realtime.Options(None, mic=True, local_only=True, early=True)
        with self.assertRaises(ValueError):
            realtime.Options(self.session.source, mic=True, early=True, operate=True,
                             provider=LOCAL_VISION)
        realtime.Options(None, mic=True, early=True, provider=LOCAL_VISION)
        for old in ("stella", "tide", "text"):
            with self.assertRaises(ValueError):
                realtime.Options(None, mic=True, local_only=old)

    def test_voice_only_does_not_read_pixels(self):
        factory = Mock(side_effect=AssertionError("capture"))
        session = realtime.Session(
            realtime.Options(None, mic=True, local_only=True), Mock(), factory=factory
        )
        session.start()
        self.assertTrue(self.job.matches(self.job.words, session, self.event))
        session.close()
        factory.assert_not_called()

    def test_local_room_cannot_enable_automatic_uploads_or_speech(self):
        for invalid in (dict(early=True), dict(ocr=True)):
            with self.assertRaises(ValueError):
                realtime.Options(None, mic=True, local_only=True, **invalid)
        with self.assertRaises(ValueError):
            realtime.Options(self.session.source, mic=True, local_only=True, alerts=True)

    def test_reject_invalid_voice_options(self):
        for args in (
            dict(),
            dict(mic=True),
            dict(local_only=True),
            dict(mic=True, local_only="x"),
            dict(mic=True, local_only=True, alerts=True),
            dict(mic=True, local_only=True, operate=True),
        ):
            with self.subTest(options=args), self.assertRaises(ValueError):
                realtime.Options(None, **args)
