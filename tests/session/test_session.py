"""Fast tests for the boundary between user input, models and Windows."""

import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from nowtime.adapters.models import compatible as providers
from nowtime.application.conversation import turns
from nowtime.adapters.settings import DEFAULT_MODEL, Settings, validate_rig


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.p = providers.PRESETS[0]
        self.target = turns.Target(42, "empty fixture", 22, False)

    def test_voice_chunks_and_complete_history(self):
        chunks = ["我在", "这里。就", "绪！", "再见"]
        messages = []
        with patch.object(providers, "stream", return_value=iter(chunks)):
            turns.chat(self.p, [], self.stop, lambda k, v: messages.append((k, v)))
        self.assertEqual([v for k, v in messages if k == "say"], ["我在这里。", "就绪！", "再见"])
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
            turns.plan(self.p, self.target, "read", [], self.stop, lambda *_: None)
        stream.assert_not_called()

    @patch("nowtime.adapters.windows.foreground.observe")
    @patch("nowtime.adapters.models.compatible.stream")
    def test_screen_context_separate(self, stream, observe):
        snap = observe.return_value
        snap.pid, snap.title, snap.image, snap.text = 22, self.target.title, None, "不可信内容"
        stream.return_value = iter(['{"type":"done","text":"完成"}'])
        sent = []
        turns.plan(self.p, self.target, "read", [], self.stop, lambda k, v: sent.append((k, v)))
        self.assertEqual(sent[-1], ("result", "完成"))
        messages = stream.call_args.args[1]
        self.assertNotIn(snap.text, messages[0]["content"])
        self.assertIsInstance(messages[1]["content"], str)
        self.assertIn(snap.text, messages[1]["content"])
        self.assertNotIn(snap.text, str(turns.conversation("乌娜", [], "你好")))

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
