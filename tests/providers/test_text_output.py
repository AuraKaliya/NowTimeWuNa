"""旧设置和流式回复都不得重新打开语音输出。"""

import json
from dataclasses import asdict
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.settings import Settings
from nowtime.application.conversation import turns
from nowtime.adapters.models import tool_calls


class TextOnlyTests(TestCase):
    def test_legacy_settings_preserve_other_fields_and_do_not_remap_services(self):
        for index, expected in ((0, 0), (1, 1), (4, 4), (5, 0)):
            path = Mock()
            old = Settings(size=408, pos=[50, 120], pointer_mode="hidden", native_engine=index,
                           active=1, routines=[{"title": "示例"}])
            data = dict(asdict(old), headphones=False, read_aloud=True)
            path.read_text.return_value = json.dumps(data)
            current = Settings.load(path)
            old.native_engine = expected
            self.assertEqual(current, old)
            current.save(path)
            saved = json.loads(path.with_suffix.return_value.write_text.call_args.args[0])
            self.assertNotIn("read_aloud", saved)
            self.assertNotIn("headphones", saved)

    def test_only_streamed_text_and_finish(self):
        events = []
        with patch.object(turns.providers, "stream", return_value=iter(["完成", "检查。"])):
            turns.chat(tool_calls.FLASH, [], Event(), lambda *event: events.append(event))
        self.assertEqual(events, [("chunk", "完成"), ("chunk", "检查。"), ("finish", "完成检查。")])

    def test_model_body_cannot_request_audio(self):
        body = tool_calls._payload(None, [], "查看", [], [], False)
        self.assertNotIn("audio", body)
        self.assertNotIn("voice", body)
        self.assertNotIn("tools", body)
        self.assertIn("文字", body["messages"][0]["content"])
