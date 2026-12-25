"""Local WebSocket, fake HTTP and silence only. No external service or audio device."""

import asyncio
import json
import os
import queue
import threading
import time
import unittest
from unittest.mock import patch

import httpx
from websockets.sync.server import serve

from nowtime.adapters.models.deepseek import speech as ds
from nowtime.adapters.models.live.wire import DirectConnection

KEY = "fixture-only-no-auth"
SECRET = "untrusted-detail"
END = '{"event":"finish","code":"success"}'
CLIENT = httpx.AsyncClient


def wait_for(test, timeout=3):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if test():
            return
        time.sleep(0.005)
    raise AssertionError("local speech transport timeout")


def disallow_http(*args, **kwargs):
    raise AssertionError("Unexpected HTTP request")


class LocalVoice(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.headers = []
        self.requests = []
        self.peers = queue.Queue()
        self.status = None
        self.socket = self.enterContext(patch.object(ds, "DirectConnection", side_effect=self.connect))
        self.http = self.enterContext(patch.object(ds.httpx, "AsyncClient", side_effect=disallow_http))
        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": KEY}))
        self.server = self.enterContext(
            serve(
                self.handle,
                "127.0.0.1",
                0,
                process_request=self.handshake,
                compression=None,
                close_timeout=0.5,
            )
        )
        self.port = self.server.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.s = ds.DeepSpeaker(lambda k, v: self.events.append((k, v)))

    def handle(self, ws):
        self.peers.put(ws)
        ws.wait_closed()

    def handshake(self, ws, request):
        self.requests.append(request.path)
        if self.status:
            reply = ws.respond(self.status, SECRET)
            reply.headers["Location"] = f"ws://127.0.0.1:{self.port}/other"
            return reply

    def tearDown(self):
        self.s.close()
        self.assertTrue(self.s.wait_closed())
        self.server.shutdown()
        self.thread.join(1)
        self.assertFalse(self.thread.is_alive())
        self.assertNotIn(KEY, str(self.events))
        self.assertNotIn(SECRET, str(self.events))

    def connect(self, url, **options):
        self.headers.append((url, options["additional_headers"]))
        return DirectConnection(f"ws://127.0.0.1:{self.port}/tts", **options)

    def open(self):
        self.s.begin()
        return self.peers.get(timeout=3)

    def completed(self):
        wait_for(lambda: self.events and self.events[-1] == ("done", True))
        self.assertFalse(self.s.pending)

    def test_shutdown_closes_transmitting_socket_before_event_loop(self):
        peer = self.open()
        self.s.feed("音频接收中")
        peer.recv(timeout=2)
        peer.send(bytes(480))
        wait_for(lambda: any(kind == "pcm" for kind, _ in self.events))
        self.s.close()
        self.assertTrue(self.s.wait_closed())
        self.assertTrue(peer.wait_closed(timeout=1))
        self.assertIn(peer.close_code, (1000, 1001))

    def test_tentative_connection_does_not_send_even_if_misfed(self):
        self.s.prepare()
        peer = self.peers.get(timeout=3)
        self.s.prepare()
        self.assertFalse(self.s.pending)
        self.s.feed("未定稿")
        self.s.finish()
        with self.assertRaises(TimeoutError):
            peer.recv(timeout=0.05)
        self.s.begin()
        self.assertTrue(self.s.pending)
        self.s.feed("定稿")
        self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "text", "text": "定稿"})
        self.assertEqual(len(self.headers), 1)
        self.s.stop()

    def test_cancel_preparation_closes_without_any_playback(self):
        self.s.prepare()
        peer = self.peers.get(timeout=3)
        self.s.stop()
        self.assertFalse(self.s.pending)
        self.assertTrue(peer.wait_closed(timeout=2))
        self.assertFalse(self.events)

    def preview(self):
        self.assertTrue(self.s.speculate())
        self.assertFalse(self.s.speculate())
        self.assertFalse(self.s.pending)
        peer = self.peers.get(timeout=3)
        self.s.feed("候选")
        self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "text", "text": "候选"})
        return peer, self.s._active

    def test_commit_completed_preview_reuses_socket_without_replay(self):
        self.s.prepare()
        self.assertFalse(self.s.commit_preview())
        peer, turn = self.preview()
        self.s.finish()
        self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "finish_text"})
        peer.send(bytes(201))
        peer.send(bytes(279))
        peer.send(END)
        self.assertTrue(peer.wait_closed(timeout=2))
        self.assertFalse(self.s.pending)
        self.assertFalse(self.events)
        self.assertEqual(len(turn.held), 480)
        self.assertTrue(self.s.commit_preview())
        self.assertFalse(self.s.commit_preview())
        self.completed()
        self.assertFalse(turn.held)
        self.assertEqual(self.events, [("pcm", bytes(480)), ("done", True)])
        self.assertEqual(len(self.headers), 1)

    def test_commit_during_stream_and_continue_on_original_socket(self):
        peer, turn = self.preview()
        peer.send(bytes(481))
        wait_for(lambda: len(turn.held) == 480)
        self.assertFalse(self.events)
        self.assertFalse(self.s.pending)
        self.assertTrue(self.s.commit_preview())
        self.assertTrue(self.s.pending)
        self.assertFalse(self.s.speculate())
        self.assertEqual(self.events, [("pcm", bytes(480))])
        self.s.feed("定稿后续")
        self.assertEqual(json.loads(peer.recv(timeout=2))["text"], "定稿后续")
        self.s.finish()
        self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "finish_text"})
        peer.send(bytes(239))
        peer.send(END)
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(480)), ("pcm", bytes(240)), ("done", True)])

    def test_commit_before_first_packet(self):
        self.assertTrue(self.s.speculate())
        self.assertTrue(self.s.commit_preview())
        self.assertTrue(self.s.pending)
        self.assertFalse(self.s.commit_preview())
        self.s.feed("定稿")
        self.s.finish()
        peer = self.peers.get(timeout=3)
        self.assertEqual(json.loads(peer.recv(timeout=2))["text"], "定稿")
        peer.recv(timeout=2)
        peer.send(bytes(120))
        peer.send(END)
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(120)), ("done", True)])

    def test_cancel_or_replace_held_preview_never_releases_audio(self):
        peer, turn = self.preview()
        peer.send(bytes(480))
        wait_for(lambda: len(turn.held) == 480)
        self.s.stop()
        self.assertFalse(self.s.commit_preview())
        self.assertFalse(turn.held)
        self.assertTrue(peer.wait_closed(timeout=2))
        self.assertFalse(self.events)
        second, new_turn = self.preview()
        second.send(bytes(1440))
        wait_for(lambda: len(new_turn.held) == 1440)
        replacement = self.open()
        self.assertFalse(new_turn.held)
        self.assertFalse(self.s.commit_preview())
        self.assertTrue(second.wait_closed(timeout=2))
        self.s.feed("替代")
        self.s.finish()
        self.assertEqual(json.loads(replacement.recv(timeout=2))["text"], "替代")
        replacement.recv(timeout=2)
        replacement.send(bytes(360))
        replacement.send(END)
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(360)), ("done", True)])

    def test_failed_preview_has_no_audible_or_error_events_and_allows_restart(self):
        peer, turn = self.preview()
        peer.send(bytes(480))
        wait_for(lambda: len(turn.held) == 480)
        peer.close()
        wait_for(lambda: self.s._active is None)
        self.assertFalse(self.events)
        self.assertFalse(turn.held)
        self.assertFalse(self.s.commit_preview())
        fresh = self.open()
        self.s.feed("重新发起")
        self.s.finish()
        fresh.recv(timeout=2)
        fresh.recv(timeout=2)
        fresh.send(bytes(120))
        fresh.send(END)
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(120)), ("done", True)])
        self.http.assert_not_called()

    def test_invalid_or_oversize_preview_is_discarded_silently(self):
        self.assertTrue(self.s.speculate())
        self.s.finish()
        self.assertFalse(self.s.commit_preview())
        self.assertTrue(self.s.speculate())
        self.s.feed("汉" * 5001)
        self.assertFalse(self.s.commit_preview())
        self.assertFalse(self.s.pending)
        self.assertFalse(self.events)

    def test_preview_backpressure_preserves_bounds_and_remaining_audio(self):
        peer, turn = self.preview()
        self.s.finish()
        peer.recv(timeout=2)
        peer.send(bytes(124))
        peer.send(bytes(ds._PREVIEW_CAP + 5040 - 124))
        peer.send(END)
        wait_for(lambda: len(turn.held) == ds._PREVIEW_CAP)
        self.assertFalse(self.events)
        self.assertFalse(self.s.pending)
        self.assertEqual(turn.size, ds._PREVIEW_CAP)
        self.assertTrue(self.s.commit_preview())
        self.completed()
        self.assertEqual(sum(len(p) for k, p in self.events if k == "pcm"), ds._PREVIEW_CAP + 5040)
        self.assertFalse(turn.held)
        self.assertTrue(all(k == "pcm" for k, _ in self.events[:-1]))

    def test_close_while_preview_backpressured(self):
        peer, turn = self.preview()
        peer.send(bytes(ds._PREVIEW_CAP * 2))
        wait_for(lambda: len(turn.held) == ds._PREVIEW_CAP)
        self.s.close()
        self.assertTrue(self.s.wait_closed())
        self.assertTrue(peer.wait_closed(timeout=2))
        self.assertFalse(self.s.commit_preview())
        self.assertFalse(self.s.speculate())
        self.assertFalse(turn.held)
        self.assertFalse(self.events)

    def test_http_fallback_also_obeys_preview_gate(self):
        self.status = 426
        self.http.side_effect = lambda **opts: CLIENT(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200, headers={"content-type": "audio/pcm"}, content=bytes(240)
                )
            ),
            **opts,
        )
        self.assertTrue(self.s.speculate())
        turn = self.s._active
        self.s.feed("候选回答。")
        self.s.finish()
        wait_for(lambda: len(turn.held) == 240)
        self.assertFalse(self.events)
        self.assertTrue(self.s.commit_preview())
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(240)), ("done", True)])

    def test_incremental_preconnect_and_pcm_before_finish(self):
        peer = self.open()
        self.assertTrue(self.s.pending)
        self.assertEqual(
            self.headers,
            [
                (
                    "wss://api.deepseek.com/v1/tools/tts?voice_id=stella&format=pcm",
                    {"Authorization": "Bearer " + KEY},
                )
            ],
        )
        with self.assertRaises(TimeoutError):
            peer.recv(timeout=0.04)
        for part in ["第一段", " ", "第二段。"]:
            self.s.feed(part)
            self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "text", "text": part})
        peer.send(bytes(121))
        peer.send(bytes(359))
        wait_for(lambda: len(self.events) == 2)
        self.assertEqual(self.events, [("pcm", bytes(120)), ("pcm", bytes(360))])
        self.s.finish()
        self.s.finish()
        self.s.feed("late")
        self.assertEqual(json.loads(peer.recv(timeout=2)), {"event": "finish_text"})
        self.assertTrue(self.s.pending)
        peer.send(END)
        self.completed()
        self.http.assert_not_called()

    def test_silent_action_cannot_play_unsolicited_audio(self):
        peer = self.open()
        peer.send(bytes(960))
        time.sleep(0.05)
        self.s.finish()
        self.completed()
        self.assertEqual(self.events, [("done", True)])

    def test_empty_actions_finish_without_error_even_if_preconnect_failed(self):
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.s.begin()
        self.s.feed("   ")
        time.sleep(0.05)
        self.s.finish()
        self.completed()
        self.assertEqual(self.events, [("done", True)])
        self.socket.assert_not_called()

    def test_new_turn_supersedes_old_socket_after_barge_in(self):
        peer = self.open()
        self.s.feed("旧")
        peer.recv(timeout=2)
        peer.send(bytes(2 * 48000))
        wait_for(lambda: self.events)
        self.s.stop()
        self.assertFalse(self.s.pending)
        self.events.clear()
        self.s.feed("过期")
        self.s.finish()
        next_peer = self.open()
        self.s.feed("新")
        self.s.finish()
        self.assertEqual(json.loads(next_peer.recv(timeout=2))["text"], "新")
        self.assertEqual(json.loads(next_peer.recv(timeout=2))["event"], "finish_text")
        next_peer.send(bytes(48))
        next_peer.send(END)
        self.completed()
        self.assertEqual(self.events, [("pcm", bytes(48)), ("done", True)])

    def test_implicit_replacement_and_stalled_handshake(self):
        started = threading.Event()

        async def stall(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.socket.side_effect = stall
        self.s.begin()
        self.s.feed("未发送")
        self.assertTrue(started.wait(2))
        self.socket.side_effect = self.connect
        self.open()
        self.s.finish()
        self.completed()
        self.assertEqual(self.events, [("done", True)])
        self.s.close()
        self.s.begin()
        self.assertFalse(self.s.pending)

    def test_broken_finish_and_alignment(self):
        for control in [
            END,
            json.dumps({"event": "finish", "code": "content_filter", "message": SECRET}),
            SECRET,
        ]:
            with self.subTest(control=control):
                self.events.clear()
                peer = self.open()
                self.s.feed("测试")
                self.s.finish()
                peer.recv(timeout=2)
                peer.recv(timeout=2)
                peer.send(bytes(1))
                peer.send(control)
                self.completed()
                self.assertEqual([k for k, _ in self.events], ["error", "done"])
                self.http.assert_not_called()

    def test_half_read_socket_does_not_replay(self):
        peer = self.open()
        self.s.feed("测试")
        self.s.finish()
        peer.recv(timeout=2)
        peer.send(bytes(8))
        peer.close()
        self.completed()
        self.assertEqual([k for k, _ in self.events], ["pcm", "error", "done"])
        self.http.assert_not_called()

    def test_auth_and_throttling_and_redirect_never_fall_back(self):
        for status in (401, 402, 403, 429, 307):
            with self.subTest(status=status):
                self.events.clear()
                self.requests.clear()
                self.status = status
                self.s.begin()
                self.s.feed("测试")
                self.s.finish()
                self.completed()
                self.assertEqual([k for k, _ in self.events], ["error", "done"])
                self.assertEqual(self.requests, ["/tts"])
                self.http.assert_not_called()

    def test_upgrade_denied_uses_ordered_same_origin_http(self):
        self.status = 426
        bodies = []

        def on_request(req):
            bodies.append((str(req.url), req.headers["Authorization"], json.loads(req.content)))
            return httpx.Response(200, headers={"content-type": "audio/pcm"}, content=bytes(480))

        self.http.side_effect = lambda **opts: CLIENT(transport=httpx.MockTransport(on_request), **opts)
        self.s.begin()
        self.s.feed("先说这一句。")
        wait_for(lambda: self.events)
        self.assertEqual(self.events, [("pcm", bytes(480))])
        self.s.feed("最后一句")
        self.s.finish()
        self.completed()
        self.assertEqual([k for k, _ in self.events], ["pcm", "pcm", "done"])
        self.assertEqual(
            bodies,
            [
                (
                    "https://api.deepseek.com/v1/tools/tts",
                    "Bearer " + KEY,
                    {"voice_id": "stella", "format": "pcm", "text": t},
                )
                for t in ("先说这一句。", "最后一句")
            ],
        )
        self.assertFalse(self.http.call_args.kwargs["follow_redirects"])
        self.assertFalse(self.http.call_args.kwargs["trust_env"])

    def test_reject_html_disguised_as_success(self):
        self.status = 405
        self.http.side_effect = lambda **opts: CLIENT(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text=SECRET)
            ),
            **opts,
        )
        self.s.begin()
        self.s.feed("不要播放")
        self.s.finish()
        self.completed()
        self.assertEqual([k for k, _ in self.events], ["error", "done"])

    def test_key_and_voice_validation(self):
        with self.assertRaises(ValueError):
            ds.DeepSpeaker(lambda *a: None, voice="tide&redirect=other")
        os.environ["DEEPSEEK_API_KEY"] = KEY + "\nx-inject"
        self.s.begin()
        self.s.feed("不发送")
        self.s.finish()
        self.completed()
        self.assertEqual([k for k, _ in self.events], ["error", "done"])
        self.socket.assert_not_called()
        self.http.assert_not_called()

    def test_data_limit_and_close(self):
        self.s.begin()
        self.s.feed("汉" * 5001)
        self.s.finish()
        self.completed()
        self.assertEqual([k for k, _ in self.events], ["error", "done"])
        self.s.close()
        self.s.begin()
        self.assertFalse(self.s.pending)


if __name__ == "__main__":
    unittest.main()
