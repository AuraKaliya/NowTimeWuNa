"""Protocol integration against private, ephemeral 127.0.0.1 WebSockets.

Use the actual application socket client, threading, JSON codecs and JPEG path.
Only the endpoint and credential lookup are substituted. No microphones, output
devices, API credentials, user windows or public network are involved.
"""

from tests.native.fixtures.loopback import FAKE, kind, loopback, send, take
import base64
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from websockets.exceptions import ConnectionClosedOK

from nowtime.adapters.models.live.protocol import ENGINES, LiveError
from nowtime.adapters.models.live.wire import Wire, probe

QWEN = next(e for e in ENGINES if e.workspace)
TOOL = {
    "name": "inspect",
    "description": "查看可操作的控件",
    "parameters": {"type": "object", "properties": {}},
}

UP = bytes(640)  # 20 ms of silence at 16 kHz


def fixture():
    with BytesIO() as output:
        Image.new("RGB", (128, 72), (10, 20, 30)).save(output, "JPEG")
        return base64.b64encode(output.getvalue()).decode("ascii")


def wait_for(test):
    deadline = time.monotonic() + 3
    while not test():
        if time.monotonic() > deadline:
            raise AssertionError("Expected loopback event did not arrive")
        time.sleep(0.005)


def latest(*, max_age):
    return None


@contextmanager
def running(engine, source=latest):
    events = []
    with loopback() as peers:
        client = Wire(engine, "本地测试", [TOOL], source, lambda k, v: events.append((k, v)))
        try:
            client.start()
            yield client, peers, events
        finally:
            client.close()
            if not client.wait_closed(3):
                raise AssertionError("Wire did not stop")


class WireTests(unittest.TestCase):
    def handshake(self, peer, engine, *, test_only=False):
        headers = peer.request.headers
        self.assertEqual(peer.request.path, "/test")
        self.assertEqual(headers["authorization"], "Bearer " + FAKE)
        self.assertNotIn("x-goog-api-key", headers)
        send(peer, {"type": "session.created"})
        request = take(peer)
        self.assertEqual(kind(request), "session.update")
        self.assertEqual(request["session"]["modalities"], ["text"])
        self.assertNotIn("output", request["session"]["audio"])
        self.assertEqual(request["session"].get("tools", []),
                         [] if test_only else [{"type": "function", "function": TOOL}])
        send(peer, {"type": "session.updated", "session": {"modalities": ["text"]}})

    def test_probe_sends_no_tools_or_media(self):
        for engine in ENGINES[:2]:
            with self.subTest(model=engine.model), loopback() as peers, ThreadPoolExecutor(1) as pool:
                task = pool.submit(probe, engine, threading.Event(), timeout=4)
                peer = peers.get(timeout=3)
                self.handshake(peer, engine, test_only=True)
                with self.assertRaises(ConnectionClosedOK):
                    peer.recv(timeout=3)
                self.assertIsNone(task.result(timeout=3))

    def test_auth_does_not_follow_redirect(self):
        for engine in ENGINES[:2]:
            requests = []

            def redirect(ws, request, requests=requests):
                requests.append(
                    (
                        request.path,
                        request.headers.get("authorization") or request.headers.get("x-goog-api-key"),
                    )
                )
                reply = ws.respond(307, "Redirect")
                reply.headers["Location"] = "/do-not-follow"
                return reply

            with (
                self.subTest(model=engine.model),
                loopback(redirect),
                self.assertRaises(LiveError) as result,
            ):
                probe(engine, threading.Event(), timeout=3)
            self.assertNotIn(FAKE, str(result.exception))
            self.assertEqual(requests, [("/test", "Bearer " + FAKE if engine.region else FAKE)])

    def test_stopping_before_ready_is_cancellable(self):
        with running(QWEN) as (client, peers, events):
            peer = peers.get(timeout=3)
            client.pcm(UP)
            self.assertFalse(client.command("text", "never send"))
            client.close()
            self.assertTrue(client.wait_closed(2))
            with self.assertRaises(ConnectionClosedOK):
                peer.recv(timeout=2)
            self.assertEqual(events, [])
            self.assertFalse(client.ready.is_set())

    def test_missing_confirmation_never_starts_input(self):
        with running(QWEN) as (client, peers, events):
            peer = peers.get(timeout=3)
            send(peer, {"type": "session.created"})
            self.assertEqual(kind(take(peer)), "session.update")
            send(peer, {"type": "session.updated", "session": {"modalities": ["audio"]}})
            wait_for(lambda: any(k == "error" for k, _ in events))
            self.assertFalse(client.ready.is_set())
            self.assertFalse(client.mic_bytes)
            self.assertFalse(client.frames)

    def test_video_and_mic_continue_while_text_arrives(self):
        image = fixture()
        source = lambda **_: SimpleNamespace(image=image, created=time.monotonic())
        with running(QWEN, source) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, QWEN)
            self.assertTrue(client.ready.wait(2))
            send(peer, {"type": "response.created", "response": {"id": "r"}})
            send(peer, {"type": "response.text.delta", "response_id": "r", "delta": "进度"})
            for _ in range(8):
                client.pcm(UP)
                time.sleep(0.025)
            wait_for(lambda: client.frames == 1 and ("caption", "进度") in events)
            self.assertEqual(client.mic_bytes, 8 * len(UP))
            self.assertNotIn("audio", [k for k, _ in events])
            send(peer, {"type": "response.audio.delta", "response_id": "r", "delta": "secret"})
            wait_for(lambda: any(k == "error" for k, _ in events))
            self.assertNotIn("secret", str(events))
            self.assertNotIn("audio", [k for k, _ in events])

    def test_slow_or_stopped_video_does_not_block_mic_or_publish_late_frame(self):
        entered, release = threading.Event(), threading.Event()
        image = fixture()
        def compress(value):
            entered.set()
            release.wait(3)
            return value
        source = unittest.mock.Mock(return_value=SimpleNamespace(image=image, created=time.monotonic()))
        with patch("nowtime.adapters.models.live.wire.video_image", compress), running(QWEN, source) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, QWEN)
            self.assertTrue(client.ready.wait(2))
            client.pcm(UP)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(kind(take(peer)), "input_audio_buffer.append")
                client.pcm(UP)
                self.assertEqual(kind(take(peer)), "input_audio_buffer.append")
                source.return_value = None
            finally:
                release.set()
            for _ in range(5):
                client.pcm(UP)
                time.sleep(0.03)
            self.assertFalse(client.frames)

    def test_encoding_cannot_cross_recovery(self):
        """异步编码完成时来源已恢复，仍应丢弃上一段画面。"""
        import asyncio

        async def exercise():
            """直接推动发送循环，两次调用之间模拟快速恢复。"""
            before = SimpleNamespace(image=fixture(), created=time.monotonic(), continuity=0)
            source = unittest.mock.Mock(return_value=before)
            client = Wire(QWEN, "", [], source, lambda *_: None)
            client.ready.set()
            client.codec.video = unittest.mock.Mock(return_value=["video"])
            client.pcm(UP)
            await client._outgoing(None)
            await client._encoding
            source.return_value = SimpleNamespace(image=before.image, created=time.monotonic(), continuity=1)
            client.pcm(UP)
            await client._outgoing(None)
            self.assertEqual(client.frames, 0)
            client.codec.video.assert_not_called()
            client.pcm(UP)
            await client._outgoing(None)
            await client._encoding
            client.pcm(UP)
            await client._outgoing(None)
            self.assertEqual(client.frames, 1)

        with patch("nowtime.adapters.models.live.wire._write"):
            asyncio.run(exercise())

    def test_microphone_gap_does_not_splice_a_command(self):
        client = Wire(QWEN, "", [], latest, lambda *_: None)
        client.ready.set()
        for _ in range(21):
            client.pcm(UP)
        self.assertIn("积压", client._fault)
        client.close()

    def test_server_error_redacted_and_closed(self):
        with running(QWEN) as (client, peers, events):
            peer = peers.get(timeout=3)
            send(peer, {"type": "error", "error": {"message": "private fixture"}})
            wait_for(lambda: any(k == "error" for k, _ in events))
            self.assertNotIn("private fixture", str(events))
            self.assertTrue(client.wait_closed(2))


    def test_qwen_correction_suppresses_old_outputs_and_returns_tool_result(self):
        with running(QWEN) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, QWEN)
            self.assertTrue(client.ready.wait(2))
            send(peer, {"type": "response.created", "response": {"id": "r1"}})
            send(
                peer, {"type": "response.text.delta", "response_id": "r1", "delta": "之前"}
            )
            wait_for(lambda: ("caption", "之前") in events)
            self.assertTrue(client.command("interrupt"))
            self.assertTrue(client.command("text", "改看这里"))
            self.assertEqual(kind(take(peer)), "response.cancel")
            self.assertEqual(take(peer)["item"]["content"][0]["text"], "改看这里")
            self.assertEqual(kind(take(peer)), "response.create")
            call = {
                "type": "response.function_call_arguments.done",
                "name": "inspect",
                "arguments": "{}",
                "call_id": "call.1",
            }
            send(peer, dict(call, response_id="r1", call_id="outdated"))
            send(peer, {"type": "response.created", "response": {"id": "r2"}})
            send(peer, dict(call, response_id="r2"))
            send(peer, {"type": "response.done", "response": {"id": "r2", "status": "completed"}})
            wait_for(lambda: ("call", ("call.1", "inspect", {})) in events)
            self.assertTrue(client.command("result", "call.1", "inspect", {"state": "就绪"}))
            item = take(peer)["item"]
            self.assertEqual(item["call_id"], "call.1")
            self.assertEqual(json.loads(item["output"]), {"state": "就绪"})
            self.assertEqual(kind(take(peer)), "response.create")
            self.assertEqual(len([k for k, v in events if k == "call"]), 1)
            self.assertFalse([v for k, v in events if k == "error"])
