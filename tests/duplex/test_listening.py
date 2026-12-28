"""使用陌生控件、更新画面及改口验证边听边定位。"""

from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.conversation.listening import ListeningPreview
from nowtime.application.session import ActionFence, Session, Options
from nowtime.core.observation import Source
from tests.support.frames import frame


class ListeningTests(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.session = Session(Options(Source(22, "示例", 1), mic=True), Mock(), lambda *_: self.feed)
        self.addCleanup(self.session.close)
        self.owner = Mock(session=self.session, busy=False, pending=None, working=False, deep=None,
                          modal=None, action_fence=ActionFence())
        self.cursor = self.owner.panel.virtual_cursor
        self.preview = ListeningPreview(self.session)
        self.base = frame(10, "晶格剪影", image="frame")
        item = self.base.snapshot.controls[0]
        self.first = replace(item, checked=False, box=(22, 31, 80, 72))
        self.other = replace(item, name="柚木纹理", runtime_id=(3,), box=(312, 142, 400, 225), checked=True)
        self.show(self.first, self.other)

    def show(self, *nodes):
        self.session.latest_version += 1
        snap = replace(self.base.snapshot, controls=nodes)
        self.feed.latest.return_value = replace(self.base, version=self.session.latest_version, snapshot=snap)

    def tearDown(self):
        self.owner.direct.assert_not_called()
        self.owner.execute.assert_not_called()
        self.owner.launch.assert_not_called()
        self.assertEqual(self.session.dialogue, [])

    def test_read_only_observation_and_retraction_before_final(self):
        self.preview.revise(self.owner, "我想先看看这里的晶格 剪影是否")
        self.feed.refresh.assert_called_once()
        pos, text = self.cursor.call_args.args
        self.assertIsNotNone(pos)
        self.assertIn("未勾选", text)
        self.preview.revise(self.owner, "别改晶格剪影，先帮我看看柚木纹理")
        new, text = self.cursor.call_args.args
        self.assertNotEqual(new, pos)
        self.assertIn("已勾选", text)
        self.preview.revise(self.owner, "")
        self.cursor.assert_called_with(None, "")
        self.assertFalse(self.session.owns(self.base.snapshot))

    def test_new_frame_wakes_preview_without_a_timer_or_a_second_commit(self):
        """模拟采样线程只投递唤醒，界面直接消费最近帧，心跳不重复定位。"""
        from nowtime.application.modes.standard import LiveLink
        from nowtime.application.conversation import local_intent

        s, c = self.session, self.owner
        link = LiveLink.__new__(LiveLink)
        link.owner, link.current, link.listening_preview = c, s, self.preview
        c.closing = False
        c.near, c.listening = True, True
        self.feed.history.return_value = ()
        s.start(notify_frames=True)
        self.show(self.other)
        self.preview.revise(c, "帮我看看晶格剪影")
        self.assertIsNone(self.preview.mark)
        self.show(self.first)
        s.latest_version -= 1
        s.receive("frame", self.feed.latest.return_value)
        with patch.object(local_intent, "mentioned", wraps=local_intent.mentioned) as locate:
            link.deliver(*s.notify.call_args.args)
            self.assertIn("晶格剪影", self.preview.mark[1])
            link.tick()
            self.assertEqual(locate.call_count, 1)
            self.preview.revise(c, "改成柚木纹理")
            self.assertIsNone(self.preview.mark)
            self.assertEqual(locate.call_count, 2)

    def test_control_moves_changes_then_disappears(self):
        self.preview.revise(self.owner, "切换晶格剪影")
        self.show(replace(self.first, checked=True, box=(40, 50, 120, 190)))
        self.preview.tick(self.owner, monotonic())
        self.assertIn("已勾选", self.cursor.call_args.args[1])
        self.show(self.other)
        self.preview.tick(self.owner, monotonic())
        self.cursor.assert_called_with(None, "")

    def test_no_guess_for_duplicates_or_disabled_controls(self):
        for controls in ((self.first, replace(self.first, runtime_id=(6,))), (replace(self.first, blocked=True),)):
            self.show(*controls)
            self.preview.revise(self.owner, "看看晶格剪影")
            self.cursor.assert_not_called()

    def test_mismatched_frame_expiry_and_lost_share(self):
        self.preview.revise(self.owner, "找一下晶格剪影")
        self.feed.latest.return_value = replace(self.feed.latest.return_value,
                                                snapshot=replace(self.base.snapshot, pid=99))
        self.preview.tick(self.owner, monotonic())
        self.cursor.assert_called_with(None, "")
        self.show(self.first)
        self.preview.tick(self.owner, monotonic())
        self.assertIsNotNone(self.preview.mark)
        self.preview.tick(self.owner, monotonic() + 4)
        self.cursor.assert_called_with(None, "")
        self.session.close()
        self.preview.revise(self.owner, "晶格剪影")
        self.assertIsNone(self.preview.mark)

    def test_fence_and_new_pending_action_win_over_old_preview(self):
        self.owner.action_fence.released.clear()
        self.preview.revise(self.owner, "晶格剪影")
        self.cursor.assert_not_called()
        self.owner.action_fence.released.set()
        self.owner.action_fence.finished_at = monotonic()
        self.preview.tick(self.owner, monotonic())
        self.cursor.assert_not_called()
        self.owner.pending = object()
        self.preview.tick(self.owner, monotonic())
        self.assertEqual(self.preview.words, "")
