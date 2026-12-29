"""Fast tests for the boundary between user input, models and Windows."""

import json
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from nowtime.adapters.models import compatible as providers
from nowtime.application.conversation import turns
from nowtime.application.session import Session, Options
from nowtime.core.observation import Source
from time import monotonic
from nowtime.adapters.settings import DEFAULT_MODEL, Settings, validate_rig


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.p = providers.PRESETS[0]
        self.target = Source(42, "empty fixture", 22, False)

    def once(self, post, words="read"):
        """与持续共享走同一会话和模型请求。定稿前不打开采集线程。"""
        factory = Mock()
        s = Session(Options(self.target, operate=True, once=True), Mock(), factory)
        self.addCleanup(s.close)
        s.start()
        factory.assert_not_called()
        s.begin(words)
        frame, history = s.frame_for_turn(self.stop, 0)
        turns.live(self.p, frame, history, s.last_user, s.dialogue, [], "act", self.stop, post)
        with self.assertRaises(turns.desktop.DesktopError):
            s.begin("下一条")

    def test_text_chunks_and_complete_history(self):
        chunks = ["我在", "这里。就", "绪！", "再见"]
        messages = []
        with patch.object(providers, "stream", return_value=iter(chunks)):
            turns.chat(self.p, [], self.stop, lambda k, v: messages.append((k, v)))
        self.assertNotIn("say", [k for k, _ in messages])
        self.assertEqual(messages[-1], ("finish", "".join(chunks)))

    def test_cancelled_chat_never_finishes(self):
        seen = []

        def response(*args):
            yield "前半"
            self.stop.set()
            yield "后半。"

        with patch.object(providers, "stream", response):
            turns.chat(self.p, [], self.stop, lambda k, v: seen.append((k, v)))
        self.assertEqual(seen, [("chunk", "前半")])

    @patch("nowtime.adapters.windows.foreground.observe")
    @patch("nowtime.adapters.models.compatible.stream")
    def test_reused_handle_never_sent(self, stream, observe):
        observe.return_value.pid = 23
        with self.assertRaises(ValueError):
            self.once(lambda *_: None)
        stream.assert_not_called()

    @patch("nowtime.adapters.windows.foreground.observe")
    @patch("nowtime.adapters.models.compatible.stream")
    def test_screen_context_separate(self, stream, observe):
        snap = observe.return_value
        snap.hwnd, snap.created = 42, monotonic()
        snap.pid, snap.title, snap.image, snap.text = 22, self.target.title, None, "不可信内容"
        stream.return_value = iter(['{"type":"done","text":"完成"}'])
        sent = []
        self.once(lambda k, v: sent.append((k, v)))
        self.assertEqual(sent[-1], ("result", "完成"))
        messages = stream.call_args.args[1]
        self.assertNotIn(snap.text, messages[0]["content"])
        self.assertIsInstance(messages[1]["content"], str)
        self.assertIn(snap.text, messages[1]["content"])
        self.assertNotIn(snap.text, str(turns.conversation("乌娜", [], "你好")))

    def test_once_expires_without_replaying_or_starting_a_feed(self):
        """同一授权可以回读，结束后不能沿用。临时授权期间不可开启额外的持续采集。"""
        from tests.support.session_frames import SRC, frame
        for options in (dict(early=True), dict(native=object()), dict(alerts=True), dict(ocr=True)):
            with self.assertRaises(ValueError):
                Options(SRC, operate=True, once=True, **options)
        s = Session(Options(SRC, operate=True, once=True), Mock())
        s.start()
        with patch("nowtime.application.ports.observation.observe") as observe:
            with self.assertRaises(turns.desktop.DesktopError):
                s.frame_for_turn(self.stop, 0)
            observe.assert_not_called()
            s.begin("只读这个窗口")
            observe.side_effect = [frame(1), frame(2)]
            self.assertEqual(s.frame_for_turn(self.stop, 0)[0].version, 1)
            self.assertEqual(s.frame_for_turn(self.stop, 0)[0].version, 2)
            s.close()
            self.assertIsNone(s.frame_for_turn(self.stop, 0))
            self.assertEqual(observe.call_count, 2)

    def test_once_explanation_cannot_request_confirmation(self):
        """仅一次任务也把本轮最新定稿交给相同的只读判断。"""
        from tests.support.session_frames import frame

        emitted = []
        snap = replace(frame(1).snapshot, hwnd=42, title=self.target.title)
        with (patch("nowtime.application.ports.observation.observe", return_value=replace(frame(1), snapshot=snap)),
              patch.object(turns.providers, "stream", return_value=['{"type":"click","id":1}']),
              self.assertRaisesRegex(turns.desktop.DesktopError, "仅作说明")):
            self.once(lambda kind, value: emitted.append(kind), "只讲解如何勾选自动换行")
        self.assertNotIn("proposal", emitted)

    def test_untrusted_answer_cannot_request_multiple_steps(self):
        for invalid in [
            "[]",
            '[{"type":"click"}]',
            '{"type":"done","text":1}',
            '{"type":"done","text":"a","more":{}}',
            'text {"type":"click"}',
        ]:
            with self.assertRaises(ValueError):
                turns.parse_action(invalid)

    def test_valid_rig_and_invalid_path(self):
        validate_rig(DEFAULT_MODEL)
        with self.assertRaises(ValueError):
            validate_rig(Path("unrelated.json"))

    @patch.object(Path, "exists", return_value=True)
    def test_invalid_profile_fails_closed(self, _):
        current = Settings()
        data = {"profiles": [dict(vars(current.provider), base_url="https://example.invalid")]}
        with patch.object(Path, "read_text", return_value=json.dumps(data)):
            with self.assertRaises(ValueError):
                Settings.load()

    def test_history_bounded(self):
        messages = turns.conversation(
            "乌娜", [{"role": "user", "content": str(i)} for i in range(60)], "下一句"
        )
        self.assertEqual(len(messages), 18)
        self.assertEqual(messages[1]["content"], "44")
        self.assertEqual(messages[-1]["content"], "下一句")


if __name__ == "__main__":
    unittest.main()
