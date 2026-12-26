"""Offline transport tests. An explicit opt-in runs one DeepSeek greeting only."""

from tests.providers.fixtures.stream import DONE, Pieces, event, token
import json
import os
import socket
import ssl
import time
import unittest
from dataclasses import replace
from threading import Event, Timer
from unittest.mock import patch

import httpx

from nowtime.adapters.models.compatible import PRESETS, stream, validate
from nowtime.core.profiles import Provider, ProviderError, TransientProviderError


class ProviderTests(unittest.TestCase):
    def setUp(self):
        # The real client gets a test-only transport. No sockets, no user credentials.
        self.requests = []
        self.reply = httpx.Response(200, stream=Pieces(token("你好"), DONE))

        def handler(request):
            self.requests.append(request)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

        cls = httpx.AsyncClient
        self.enterContext(
            patch(
                "nowtime.adapters.models.compatible.httpx.AsyncClient",
                lambda **opts: cls(transport=httpx.MockTransport(handler), **opts),
            )
        )
        self.enterContext(
            patch.dict(
                os.environ, {"DEEPSEEK_API_KEY": "test-only", "OPENAI_API_KEY": "other-test-only"}
            )
        )
        self.cancel = Event()
        self.history = [
            {"role": "user", "content": "我叫小张。"},
            {"role": "assistant", "content": "小张好。"},
            {"role": "user", "content": "我叫什么？"},
        ]

    def read(self, provider=PRESETS[0]):
        return list(stream(provider, self.history, self.cancel))

    def test_split_utf8_sse_history_and_private_fields(self):
        content = (
            b": ping\r\n\r\n"
            + event({"choices": [{"delta": {"role": "assistant", "reasoning_content": "private"}}]})
            + token("小张")
            + token("。")
            + event({"choices": [], "usage": {"tokens": 4}})
            + DONE
        )
        self.reply = httpx.Response(200, stream=Pieces(*(bytes([b]) for b in content)))
        self.assertEqual(self.read(), ["小张", "。"])
        request = self.requests[0]
        self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer test-only")
        body = json.loads(request.content)
        self.assertEqual(body["messages"], self.history)
        self.assertTrue(body["stream"])
        self.assertEqual(body["thinking"]["type"], "disabled")

    def test_other_endpoints_do_not_get_deepseek_options(self):
        for provider in (
            PRESETS[1],
            PRESETS[2],
            Provider("兼容地址", "https://example.test/api/v1/chat/completions/", "abc", ""),
        ):
            self.reply = httpx.Response(200, stream=Pieces(token("ok"), DONE))
            self.assertEqual(self.read(provider), ["ok"])
            request = self.requests[-1]
            self.assertEqual(request.url.path.count("chat/completions"), 1)
            self.assertNotIn("thinking", json.loads(request.content))
            self.assertEqual(
                request.headers.get("authorization"),
                "Bearer other-test-only" if provider.key_env else None,
            )

    def test_image_capability(self):
        self.history[-1]["content"] = [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/"}}
        ]
        with self.assertRaises(ProviderError):
            self.read(PRESETS[2])
        self.assertFalse(self.requests)
        self.assertEqual(self.read(), ["你好"])
        self.assertEqual(json.loads(self.requests[0].content)["messages"], self.history)

    def test_json_backend(self):
        self.reply = httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        self.assertEqual(self.read(), ["ok"])

    def test_invalid_settings_do_not_send(self):
        for provider in [
            replace(PRESETS[0], base_url="https://api.deepseek.com.fake.example/"),
            replace(PRESETS[0], base_url="https://api.deepseek.com:444/v1"),
            replace(PRESETS[0], base_url="https://api.deepseek.com@other.example/v1"),
            replace(PRESETS[0], base_url="https://other.example", key_env="deepseek_api_key"),
            replace(PRESETS[0], base_url="https://api.deepseek.com/v1?token=secret"),
            replace(PRESETS[1], base_url="https://example.com/v1"),
            replace(PRESETS[1], base_url="https://api.openai.com/v1", key_env="sk-mistake"),
            replace(PRESETS[2], base_url="http://example.net/"),
            replace(PRESETS[2], model=" "),
            replace(PRESETS[2], vision="false"),
            replace(PRESETS[2], key_env=None),
        ]:
            with self.subTest(provider=provider), self.assertRaises(ProviderError):
                validate(provider)
        os.environ["DEEPSEEK_API_KEY"] = ""
        with self.assertRaises(ProviderError):
            self.read()
        self.assertFalse(self.requests)

    def test_unauthorized_does_not_echo_or_redirect(self):
        for index, code in enumerate([302, 400, 401, 402, 403, 404, 429, 500, 501, 502, 503, 504], start=1):
            self.reply = httpx.Response(
                code, text="test-only", headers={"Location": "https://example.invalid/"}
            )
            with self.assertRaises(ProviderError) as failure:
                self.read()
            self.assertIn(str(code), str(failure.exception))
            expected = TransientProviderError if code in (500, 502, 503, 504) else ProviderError
            self.assertIs(type(failure.exception), expected)
            self.assertNotIn("test-only", str(failure.exception))
            self.assertEqual(len(self.requests), index)

    def test_transport_error_classification(self):
        """只有短暂故障可交上层判断重试，证书、端点及协议配置错误不可重试。"""
        cert = httpx.ConnectError("test-only")
        cert.__cause__ = ssl.SSLCertVerificationError("test-only")
        bad_host = httpx.ConnectError("test-only")
        bad_host.__cause__ = socket.gaierror(socket.EAI_NONAME, "test-only")
        for failure, expected in (
            (httpx.ReadTimeout("test-only"), TransientProviderError),
            (httpx.ConnectError("test-only"), TransientProviderError),
            (httpx.ReadError("test-only"), TransientProviderError),
            (ConnectionResetError("test-only"), TransientProviderError),
            (httpx.RemoteProtocolError("Server disconnected"), TransientProviderError),
            (httpx.RemoteProtocolError("invalid response"), ProviderError),
            (cert, ProviderError),
            (bad_host, ProviderError),
            (httpx.InvalidURL("test-only"), ProviderError),
            (httpx.UnsupportedProtocol("test-only"), ProviderError),
            (httpx.LocalProtocolError("test-only"), ProviderError),
        ):
            self.reply = failure
            with self.subTest(failure=failure):
                with self.assertRaises(ProviderError) as caught:
                    self.read()
                self.assertIs(type(caught.exception), expected)
                self.assertNotIn("test-only", str(caught.exception))

    def test_stream_missing_finish(self):
        """没有收到完成标记的空流和已发出部分文字的流都必须中止，不能由传输层重放。"""
        for index, body in enumerate((b"", token("partial")), start=1):
            self.reply = httpx.Response(200, stream=Pieces(body))
            with self.assertRaisesRegex(TransientProviderError, "未收到完成标记"):
                self.read()
            self.assertEqual(len(self.requests), index)

    def test_malformed_truncated_or_empty_replies_cannot_complete_actions(self):
        for body in (
            b"data: {bad json}\n\n",
            DONE,
            token("partial") + event({"choices": [{"finish_reason": "length"}]}),
            event({"error": {"message": "test-only"}}),
        ):
            self.reply = httpx.Response(200, stream=Pieces(body))
            with self.assertRaises(ProviderError) as failure:
                self.read()
            self.assertIs(type(failure.exception), ProviderError)
            self.assertNotIn("test-only", str(failure.exception))

    def test_omitted_done_with_explicit_stop(self):
        self.reply = httpx.Response(
            200,
            stream=Pieces(token("ok"), event({"choices": [{"delta": {}, "finish_reason": "stop"}]})),
        )
        self.assertEqual(self.read(), ["ok"])

    def test_cancel_before_sending(self):
        self.cancel.set()
        self.assertEqual(self.read(), [])
        self.assertFalse(self.requests)

    def test_cancel_stalled_stream_before_second_chunk(self):
        pieces = Pieces(token("第一段"), None, token("迟到的回复"), DONE)
        self.reply = httpx.Response(200, stream=pieces)
        texts = stream(PRESETS[0], self.history, self.cancel)
        self.assertEqual(next(texts), "第一段")
        start = time.monotonic()
        timer = Timer(0.05, self.cancel.set)
        timer.start()
        self.assertEqual(list(texts), [])
        timer.join()
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertTrue(pieces.closed)


@unittest.skipUnless(os.getenv("NOWTIME_LIVE_DEEPSEEK") == "1", "opt-in DeepSeek smoke test")
class LiveProviderTest(unittest.TestCase):
    def test_greeting(self):
        chunks = list(
            stream(
                PRESETS[0],
                [{"role": "user", "content": "仅回复以下短语，不要引号。你好，NowTime。"}],
                Event(),
            )
        )
        self.assertTrue("你好" in "".join(chunks) and "NowTime" in "".join(chunks))


if __name__ == "__main__":
    unittest.main()
