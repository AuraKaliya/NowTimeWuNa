"""Protocol integration against private, ephemeral 127.0.0.1 WebSockets.

Use the actual application socket client, threading, JSON codecs and JPEG path.
Only the endpoint and credential lookup are substituted. No microphones, output
devices, API credentials, user windows or public network are involved.
"""

import base64
import json
import queue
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
from websockets.sync.server import serve

from nowtime import native_protocol
from nowtime.native_protocol import ENGINES, Engine, LiveError
from nowtime.native_wire import Wire, probe

GEMINI = next(e for e in ENGINES if e.duplex)
QWEN = next(e for e in ENGINES if e.workspace)
TOOL = {
    "name": "inspect",
    "description": "查看可操作的控件",
    "parameters": {"type": "object", "properties": {}},
}
FAKE = "wire-fixture-only"
UP = bytes(640)  # 20 ms of silence at 16 kHz
DOWN = bytes(960)  # 20 ms of silence at 24 kHz
MEDIA = {
    "input.audio.append",
    "input.video.append",
    "input_audio_buffer.append",
    "input_image_buffer.append",
}


def fixture():
    with BytesIO() as output:
        Image.new("RGB", (128, 72), (10, 20, 30)).save(output, "JPEG")
        return base64.b64encode(output.getvalue()).decode("ascii")


def kind(packet):
    return packet.get("type") or packet.get("event_type")


def send(ws, packet):
    ws.send(json.dumps(packet, ensure_ascii=False))


def take(ws, *, skip_media=False):
    deadline = time.monotonic() + 3
    while True:
        packet = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
        if not skip_media or kind(packet) not in MEDIA:
            return packet


def wait_for(test):
    deadline = time.monotonic() + 3
    while not test():
        if time.monotonic() > deadline:
            raise AssertionError("Expected loopback event did not arrive")
        time.sleep(0.005)


@contextmanager
def loopback(process_request=None):
    peers = queue.Queue()

    def handler(ws):
        peers.put(ws)
        ws.wait_closed()

    with serve(
        handler, "127.0.0.1", 0, process_request=process_request, compression=None, close_timeout=1
    ) as server:
        host, port = server.socket.getsockname()
        assert host == "127.0.0.1"
        address = f"ws://127.0.0.1:{port}/test"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with (
            patch.object(Engine, "endpoint", return_value=address),
            patch.object(native_protocol, "setting", return_value=FAKE),
        ):
            yield peers
    thread.join(2)
    assert not thread.is_alive()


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
        if engine.region:
            self.assertEqual(headers["authorization"], "Bearer " + FAKE)
            self.assertNotIn("x-goog-api-key", headers)
            send(peer, {"type": "session.created"})
            request = take(peer)
            self.assertEqual(kind(request), "session.update")
            self.assertEqual(
                request["session"].get("tools", []),
                [] if test_only else [{"type": "function", "function": TOOL}],
            )
            send(peer, {"type": "session.updated"})
        else:
            self.assertEqual(headers["x-goog-api-key"], FAKE)
            self.assertNotIn("authorization", headers)
            request = take(peer)
            self.assertEqual(kind(request), "interaction.create")
            self.assertEqual(request["model"], engine.model)
            self.assertEqual(
                request.get("tools", []), [] if test_only else [dict(TOOL, type="function")]
            )
            send(peer, {"event_type": "interaction.created", "interaction_id": "session_A"})

    def complete(self, peer):
        self.assertEqual(kind(take(peer, skip_media=True)), "interaction.complete")
        send(peer, {"event_type": "interaction.completed"})

    def test_probe_sends_no_tools_or_media(self):
        for engine in [GEMINI, QWEN]:
            with self.subTest(model=engine.model), loopback() as peers, ThreadPoolExecutor(1) as pool:
                task = pool.submit(probe, engine, threading.Event(), timeout=4)
                peer = peers.get(timeout=3)
                self.handshake(peer, engine, test_only=True)
                if not engine.region:
                    # Require the next message itself to be complete. No silent
                    # padding, screen packets or user commands may precede it.
                    self.assertEqual(kind(take(peer)), "interaction.complete")
                    send(peer, {"event_type": "interaction.completed"})
                with self.assertRaises(ConnectionClosedOK):
                    peer.recv(timeout=3)
                self.assertIsNone(task.result(timeout=3))

    def test_auth_does_not_follow_redirect(self):
        for engine in [GEMINI, QWEN]:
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

    def test_full_duplex_audio_while_video_streams_at_one_fps(self):
        jpeg = fixture()

        def screen(*, max_age):
            return SimpleNamespace(created=time.monotonic(), image=jpeg)

        for engine in [GEMINI, QWEN]:
            with self.subTest(model=engine.model), running(engine, screen) as (client, peers, events):
                peer = peers.get(timeout=3)
                self.handshake(peer, engine)
                self.assertTrue(client.ready.wait(2))
                if engine.region:
                    send(peer, {"type": "response.created", "response": {"id": "r1"}})
                frames = []
                sent = 0
                start = time.monotonic()
                next_pcm = start
                while len(frames) < 2 and time.monotonic() - start < 3:
                    if time.monotonic() >= next_pcm:
                        client.pcm(UP)
                        next_pcm = time.monotonic() + 0.02
                    try:
                        message = json.loads(peer.recv(timeout=0.01))
                    except TimeoutError:
                        continue
                    event = kind(message)
                    if event in ("input.video.append", "input_image_buffer.append"):
                        self.assertEqual(message.get("image") or message.get("data"), jpeg)
                        if engine.region:
                            self.assertGreater(sent, 0)
                        frames.append(time.monotonic())
                    else:
                        self.assertEqual(
                            event,
                            "input_audio_buffer.append" if engine.region else "input.audio.append",
                        )
                        block = base64.b64decode(
                            message.get("audio") or message.get("data"), validate=True
                        )
                        self.assertGreater(len(block), 0)
                        self.assertEqual(len(block) % 2, 0)
                        sent += 1
                        data = base64.b64encode(DOWN).decode("ascii")
                        if engine.region:
                            send(
                                peer,
                                {"type": "response.audio.delta", "response_id": "r1", "delta": data},
                            )
                        else:
                            send(peer, {"event_type": "output.audio.append", "data": data})
                self.assertEqual(len(frames), 2, events[:2])
                self.assertGreaterEqual(frames[1] - frames[0], 0.85)
                self.assertGreater(sent, 10)
                wait_for(lambda sent=sent: client.down_bytes == sent * len(DOWN) and client.frames >= 2)
                self.assertEqual([v for k, v in events if k == "audio"], [DOWN] * sent)
                self.assertGreater(client.mic_bytes, 10 * len(UP))
                self.assertEqual(client.frames, 2)
                client.close()
                if not engine.region:
                    self.complete(peer)
                self.assertTrue(client.wait_closed())
                self.assertFalse(client.command("text", "after close"))
                self.assertFalse([v for k, v in events if k == "error"])

    def test_server_error_redacted_and_closed(self):
        with running(GEMINI) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, GEMINI)
            self.assertTrue(client.ready.wait(2))
            send(
                peer,
                {
                    "event_type": "error",
                    "error": {"code": 403, "message": "do-not-display remote payload"},
                },
            )
            self.assertTrue(client.wait_closed())
            self.assertFalse(client.ready.is_set())
            errors = [text for key, text in events if key == "error"]
            self.assertEqual(len(errors), 1)
            self.assertNotIn("do-not-display", errors[0])
            self.assertNotIn(FAKE, errors[0])

    def test_slow_video_encoding_keeps_speech_and_tool_transport_live(self):
        entered, release = threading.Event(), threading.Event()
        jpeg = fixture()

        def compress(frame):
            entered.set()
            release.wait(3)
            return frame

        def screen(*, max_age):
            return SimpleNamespace(image=jpeg, created=time.monotonic())

        with (
            patch("nowtime.native_wire.video_image", compress),
            running(GEMINI, screen) as (client, peers, events),
        ):
            peer = peers.get(timeout=3)
            self.handshake(peer, GEMINI)
            try:
                self.assertTrue(entered.wait(2))
                client.pcm(UP)
                client.command("result", "n1", "inspect", {"ok": True})
                send(
                    peer,
                    {
                        "event_type": "output.audio.append",
                        "data": base64.b64encode(DOWN).decode("ascii"),
                    },
                )
                self.assertEqual(kind(take(peer, skip_media=True)), "function_result")
                wait_for(lambda: client.mic_bytes > 0 and any(k == "audio" for k, _ in events))
                self.assertFalse(client.frames)
            finally:
                release.set()
            wait_for(lambda: client.frames == 1)

    def test_stopped_capture_cannot_publish_a_late_frame(self):
        scheduled = threading.Event()
        release = threading.Event()
        jpeg = fixture()

        def source(*, max_age):
            scheduled.set()
            release.wait(1)
            return SimpleNamespace(created=time.monotonic(), image=jpeg)

        with running(GEMINI, source) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, GEMINI)
            self.assertTrue(scheduled.wait(2))
            client.close()
            release.set()
            self.assertEqual(kind(take(peer)), "interaction.complete")
            send(peer, {"event_type": "interaction.completed"})
            self.assertTrue(client.wait_closed())
            self.assertEqual(client.frames, 0)
            self.assertFalse([v for k, v in events if k == "error"])

    def test_qwen_correction_suppresses_old_outputs_and_returns_tool_result(self):
        with running(QWEN) as (client, peers, events):
            peer = peers.get(timeout=3)
            self.handshake(peer, QWEN)
            self.assertTrue(client.ready.wait(2))
            send(peer, {"type": "response.created", "response": {"id": "r1"}})
            send(
                peer, {"type": "response.audio_transcript.delta", "response_id": "r1", "delta": "之前"}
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

    def test_gemini_resumes_same_interaction_then_stops_cleanly(self):
        with running(GEMINI) as (client, peers, events):
            first = peers.get(timeout=3)
            self.handshake(first, GEMINI)
            self.assertTrue(client.ready.wait(2))
            send(first, {"event_type": "interaction.requires_reconnection"})
            self.assertEqual(kind(take(first, skip_media=True)), "interaction.disconnect")
            second = peers.get(timeout=3)
            self.assertEqual(second.request.headers["x-goog-api-key"], FAKE)
            self.assertEqual(take(second), {"event_type": "interaction.connect", "id": "session_A"})
            self.assertFalse(client.ready.is_set())
            self.assertFalse(client.command("result", "old", "inspect", {}))
            send(second, {"event_type": "interaction.connected"})
            wait_for(lambda: ("resumed", True) in events)
            self.assertEqual(events[:3], [("ready", True), ("drain", True), ("resumed", True)])
            send(
                second,
                {"event_type": "function_call", "call_id": "new", "name": "inspect", "arguments": {}},
            )
            wait_for(lambda: ("call", ("new", "inspect", {})) in events)
            client.command("result", "new", "inspect", {"ok": True})
            reply = take(second, skip_media=True)
            self.assertEqual(reply["event_type"], "function_result")
            self.assertEqual(reply["call_id"], "new")
            self.assertEqual(reply["result"], {"ok": True})
            send(second, {"event_type": "output.interrupted"})
            wait_for(lambda: ("interrupted", True) in events)
            client.close()
            self.complete(second)
            self.assertTrue(client.wait_closed())
            self.assertFalse([v for k, v in events if k == "error"])
