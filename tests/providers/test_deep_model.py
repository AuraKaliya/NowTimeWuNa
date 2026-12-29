"""No network, devices or user windows. Exercise the HTTP byte stream with fake credentials."""

from tests.providers.fixtures.stream import DONE, Pieces, event, token
from tests.support.frames import frame, jpeg
import asyncio
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Timer, get_ident
from unittest.mock import patch

import httpx

from nowtime.adapters.models import tool_calls as model
from nowtime.adapters.windows import foreground as desktop
from nowtime.application.modes import native_tools
from nowtime.adapters.models import compatible as providers
from nowtime.application.conversation import turns

ACTION = '{"type":"click","id":1}'
ERROR = providers.ProviderError


def chunk(*, delta=None, reason=None):
    return event({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": reason}]})


def tool(data=ACTION, *, first=True, index=0, name="act_window", ident="task_3", content=None):
    body = {"index": index, "function": {"arguments": data}}
    if first:
        body.update(id=ident, type="function")
        body["function"]["name"] = name
    return chunk(delta={"tool_calls": [body], "content": content})


CALL = chunk(reason="tool_calls")
END = chunk(reason="stop")


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.stop = Event()
        self.events = []
        self.requests = []
        self.snap = frame(10, "自动换行")
        self.output = httpx.Response(200, stream=Pieces(token("好。"), END, DONE))

        def handler(request):
            self.requests.append(request)
            return self.output

        client = httpx.AsyncClient
        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": "wire-key"}))
        self.enterContext(
            patch.object(
                httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
            )
        )
        for name in ("observe", "activate", "execute"):
            self.enterContext(patch.object(desktop, name, side_effect=AssertionError(name)))

    def ask(
        self, *pieces, operate=True, history=(), dialogue=(), steps=(), text="勾选自动换行", post=None
    ):
        if pieces:
            self.output = httpx.Response(200, stream=Pieces(*pieces))
        model.run(
            self.snap,
            history,
            text,
            dialogue,
            steps,
            operate,
            self.stop,
            post or (lambda k, v: self.events.append((k, v))),
        )

    @property
    def body(self):
        return json.loads(self.requests[-1].content)

    def test_only_authorized_autonomy_has_one_background_instruction(self):
        """实时对话、逐步确认及本轮只读均不应附带自主执行协议。"""
        for autonomous, operate, text, expected in (
            (True, True, "帮我调整显示", 1), (False, True, "打开换行", 0),
            (True, False, "这是什么", 0), (True, True, "只讲解如何调整设置", 0),
        ):
            with self.subTest(autonomous=autonomous, operate=operate, text=text):
                payload = model._payload(replace(self.snap, autonomous=autonomous), (), text, [], [], operate)
                self.assertEqual(payload["messages"][0]["content"].count("本轮在后台自主操作"), expected)
        payload = model._payload(None, (), "继续聊", [], [], False)
        self.assertNotIn("本轮在后台自主操作", payload["messages"][0]["content"])

    def test_local_vision_ends_with_user_question_and_never_gets_tools(self):
        pic = frame(10, "无关文字", image=jpeg("white"))
        q = "请只回答两个数字。"
        args = (pic, (), q, [], [])
        settings = dict(provider=providers.LOCAL_VISION)
        payload = model._payload(*args, False, **settings)
        parts = payload["messages"][-1]["content"]
        self.assertEqual(parts[-2]["type"], "image_url")
        self.assertEqual(parts[-1], {"type": "text", "text": "用户问题：" + q})
        self.assertEqual(payload["temperature"], 0)
        self.assertNotIn("tools", payload)
        with self.assertRaises(ValueError):
            model._payload(*args, True, **settings)
        cloud = model._payload(*args, False)
        self.assertEqual(cloud["messages"][-1]["content"][-1]["type"], "image_url")
        self.assertNotIn("temperature", cloud)

    def test_tool_and_content_are_independent_even_inside_a_split_character(self):
        stream = (
            b": keepalive\n\n"
            + chunk(delta={"reasoning_content": "private"})
            + token("先看")
            + tool('{"type":', content="一下。")
            + tool('"click","id":1}', first=False)
            + CALL
            + event({"choices": [], "usage": {"unused": 1}})
            + DONE
        )
        self.ask(*(bytes([b]) for b in stream))
        self.assertEqual(self.events[:2], [("chunk", "先看"), ("chunk", "一下。")])
        self.assertEqual(len(self.events), 3)
        name, plan = self.events[-1]
        self.assertEqual(name, "proposal")
        self.assertIsInstance(plan, turns.Plan)
        self.assertIs(plan.snapshot, self.snap.snapshot)
        self.assertEqual(plan.action, json.loads(ACTION))
        self.assertIn("自动换行", plan.summary)
        request = self.requests[0]
        self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer wire-key")
        self.assertEqual(self.body["model"], "deepseek-flash")
        self.assertEqual(self.body["thinking"], {"type": "disabled"})
        self.assertTrue(self.body["stream"])
        self.assertEqual(self.body["tool_choice"], "auto")
        self.assertEqual(len(self.body["tools"]), 1)
        function = self.body["tools"][0]["function"]
        self.assertEqual(function["name"], "act_window")
        self.assertEqual(function["parameters"]["required"], ["type"])
        self.assertNotIn("ticket", function["parameters"]["properties"])
        self.assertNotIn("x", function["parameters"]["properties"])
        self.assertIn("ticket", native_tools.tools(True)[1]["parameters"]["required"])

    def test_current_image_history_correction_and_completed_steps(self):
        self.snap = frame(10, "当前", image=jpeg("green"))
        history = (
            frame(7, "另一窗口", pid=33, image=jpeg("black")),
            frame(8, "编译中", image=jpeg("red")),
        )
        dialogue = [
            {"role": "user", "content": "之前的要求"},
            {"role": "assistant", "content": "已中断"},
        ]
        self.ask(history=history, dialogue=dialogue, steps=["滚动"], text="等等，刚才有什么变化")
        self.assertEqual(self.events, [("chunk", "好。"), ("finish", "好。")])
        content = self.body["messages"][1]["content"]
        self.assertIn("编译中", content[0]["text"])
        self.assertNotIn("另一窗口", content[0]["text"])
        task = json.loads(content[0]["text"].splitlines()[0])
        self.assertEqual(task["最新用户话语（优先）"], "等等，刚才有什么变化")
        self.assertEqual(task["已执行步骤"], ["滚动"])
        self.assertEqual(task["近期对话（按时间顺序）"], dialogue)
        self.assertEqual(sum(p["type"] == "image_url" for p in content), 2)
        self.assertTrue(content[-1]["image_url"]["url"].endswith(self.snap.image))
        self.assertIn("x", self.body["tools"][0]["function"]["parameters"]["properties"])

    def test_instruction_only_never_offers_or_accepts_a_click(self):
        """会话允许操作，用户本轮只问方法。错误返回的工具调用不能变成待确认步骤。"""
        words = "只讲解如何勾选自动换行"
        with self.assertRaises(ERROR):
            self.ask(tool(), CALL, DONE, operate=True, text=words)
        self.assertNotIn("tools", self.body)
        self.assertNotIn("tool_choice", self.body)
        self.assertNotIn("proposal", [kind for kind, _ in self.events])
        self.ask(token("点击复选框即可切换。"), END, DONE, operate=True, text=words)
        self.assertEqual(self.events[-1], ("finish", "点击复选框即可切换。"))

    def test_chat_and_display_provide_no_tools(self):
        for image in (self.snap, frame(10, "显示器", monitor=True, image=jpeg("blue")), None):
            self.snap = image
            self.ask(token("提问"), END, DONE, operate=False, text="我是谁")
            prompt = self.body["messages"][0]["content"]
            self.assertIn("首句", prompt)
            self.assertIn("不复述", prompt)
            self.assertNotIn("tools", self.body)
            self.assertNotIn("tool_choice", self.body)
            self.assertEqual(self.events[-1], ("finish", "提问"))
            with self.assertRaises(ERROR):
                self.ask(tool(), CALL, DONE, operate=False)
            self.assertFalse(any(k == "proposal" for k, _ in self.events))

    def test_no_model_request_when_no_window_or_empty_intent(self):
        with self.assertRaises(ValueError):
            self.ask(text="  ")
        for self.snap in (None, frame(10, "屏幕", monitor=True)):
            with self.assertRaises(ValueError):
                self.ask()
        self.assertFalse(self.requests)

    def test_partial_invalid_tool_and_unexpected_end_cannot_reach_ui(self):
        cases = [
            (tool(), CALL),
            (tool(), DONE),
            (tool(), END, DONE),
            (tool(), chunk(reason="aborted"), DONE),
            (tool(), chunk(reason="length"), DONE),
            (tool(), CALL, tool(), DONE),
            (tool(), tool(first=False, index=1), CALL, DONE),
            (tool(), tool(), CALL, DONE),
            (tool(name="other"), CALL, DONE),
            (tool(ident=""), CALL, DONE),
            (tool(index=False), CALL, DONE),
            (tool("x" * 4097), CALL, DONE),
            (tool({}), CALL, DONE),
            (tool("[]"), CALL, DONE),
            (tool('{"type":"click","id":1,"id":1}'), CALL, DONE),
            (tool('{"type":"click","id":1,"junk":true}'), CALL, DONE),
            (tool('{"type":"click","x":300,"y":400}'), CALL, DONE),
            (tool('{"type":"click","id":true}'), CALL, DONE),
            (tool('{"type":"key","key":"enter"}'), CALL, DONE),
            (chunk(delta={"server_tool_calls": [{"type": "search"}]}), END, DONE),
            (event({"error": {"message": "wire-key"}}), DONE),
            (b"data: {oops\n\n", DONE),
        ]
        for i, pieces in enumerate(cases):
            with self.subTest(index=i), self.assertRaises(ERROR) as err:
                self.ask(*pieces)
            self.assertNotIn("wire-key", str(err.exception))
        self.assertFalse(self.events)

    def test_repeated_expired_and_unavailable_controls_are_not_proposed(self):
        prior = desktop.describe(self.snap.snapshot, json.loads(ACTION))
        with self.assertRaises(ERROR):
            self.ask(tool(), CALL, DONE, steps=[prior])
        s = self.snap.snapshot
        for invalid in (
            replace(s, created=0),
            replace(s, controls=(replace(s.controls[0], blocked=True),)),
        ):
            self.snap = replace(self.snap, snapshot=invalid)
            with self.assertRaises(ERROR):
                self.ask(tool(), CALL, DONE)
        self.assertFalse(self.events)

    def test_cancelled_before_send_and_before_first_token(self):
        self.stop.set()
        self.ask()
        self.assertFalse(self.requests)
        self.stop.clear()
        timer = Timer(0.08, self.stop.set)
        timer.start()
        before = time.monotonic()
        self.ask(None, tool(), CALL, DONE)
        timer.join()
        self.assertLess(time.monotonic() - before, 1.5)
        self.assertTrue(self.output.is_closed)
        self.assertFalse(self.events)

    def test_text_chunk_before_model_completes_and_can_be_interrupted(self):
        class InFlight(httpx.AsyncByteStream):
            async def __aiter__(inner):
                yield token("先看看。")
                self.assertEqual(self.events, [("chunk", "先看看。")])
                yield tool()
                self.stop.set()
                await asyncio.sleep(0)
                yield CALL + DONE

        self.output = httpx.Response(200, stream=InFlight())
        self.ask()
        self.assertEqual(self.events, [("chunk", "先看看。")])

    def test_cancelled_during_final_validation(self):
        def validate(*args):
            self.stop.set()
            return "nothing"

        with patch.object(desktop, "describe", side_effect=validate):
            self.ask(tool(), CALL, DONE)
        self.assertFalse(self.events)

    def test_redirect_and_error_messages_never_print_headers_or_server_text(self):
        for i, status in enumerate([307, 401, 402, 429, 503], 1):
            self.output = httpx.Response(
                status, text="wire-key", headers={"Location": "https://example.invalid/"}
            )
            with self.assertRaisesRegex(ERROR, str(status)) as err:
                self.ask()
            self.assertNotIn("wire-key", str(err.exception))
            self.assertEqual(len(self.requests), i)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.clients = []
        self.requests = []
        self.loops = []
        self.events = []
        self.got_warm = Event()
        self.on_get = None
        self.on_post = None
        original = httpx.AsyncClient

        async def handle(request):
            self.requests.append(request)
            self.loops.append((asyncio.get_running_loop(), get_ident()))
            if request.method == "GET":
                self.got_warm.set()
                if self.on_get:
                    return await self.on_get()
                return httpx.Response(200, json={"data": []})
            if self.on_post:
                return await self.on_post()
            return httpx.Response(200, stream=Pieces(token("听到。"), END, DONE))

        def client(**opts):
            c = original(transport=httpx.MockTransport(handle), **opts)
            self.clients.append(c)
            return c

        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": "model-fixture"}))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=client))
        self.room = model.FlashSession()

    def tearDown(self):
        self.room.close()
        self.assertTrue(self.room.wait_closed())
        self.assertTrue(all(c.is_closed for c in self.clients))

    def ask(self, stop=None, room=None):
        model.run(
            None,
            (),
            "本地问题",
            [],
            [],
            False,
            stop or Event(),
            lambda k, v: self.events.append((k, v)),
            channel=room or self.room,
        )

    @property
    def methods(self):
        return [r.method for r in self.requests]

    def test_text_provider_is_pinned_for_entire_session_even_without_prefetch(self):
        profile = providers.Provider("Local", "http://127.0.0.1:18327/v1", "local-vl", "", True)
        room = model.FlashSession(profile)
        try:
            room.warm()
            self.ask(room=room)

            async def single():
                return httpx.Response(
                    200, json={"choices": [{"finish_reason": "stop", "message": {"content": "答案"}}]}
                )

            self.on_post = single
            self.ask(room=room)
            self.assertEqual(self.methods, ["POST", "POST"])
            for r in self.requests:
                self.assertEqual(str(r.url), "http://127.0.0.1:18327/v1/chat/completions")
                self.assertNotIn("authorization", r.headers)
                body = json.loads(r.content)
                self.assertEqual(body["model"], "local-vl")
                self.assertNotIn("thinking", body)
                self.assertNotIn("tools", body)
                self.assertNotIn("适合说出来", body["messages"][0]["content"])
            self.assertEqual(self.events[-2:], [("chunk", "答案"), ("finish", "答案")])

            async def invalid():
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"content": "拒绝", "tool_calls": [{}]},
                            }
                        ]
                    },
                )

            self.on_post = invalid
            with self.assertRaises(ERROR):
                self.ask(room=room)
        finally:
            room.close()
            self.assertTrue(room.wait_closed())

    def test_local_server_ownership_must_still_hold_when_httpx_pulls_body(self):
        class Retired:
            checks = 0

            def ensure(self, stop):
                self.checks += 1
                raise ERROR("本机视觉服务已停止。")

        server = Retired()
        room = model.FlashSession(providers.LOCAL_VISION, local_server=server)
        try:
            with self.assertRaises(ERROR):
                self.ask(room=room)
            self.assertEqual(server.checks, 1)
            self.assertFalse(self.events)
            self.assertFalse(self.requests)
        finally:
            room.close()
            self.assertTrue(room.wait_closed())

    def test_single_prewarm_then_two_inferences_share_loop_and_client(self):
        self.room.warm()
        self.assertTrue(self.got_warm.wait(2))
        self.room.warm()
        self.ask()
        self.room.warm()
        self.ask()
        self.assertEqual(self.methods, ["GET", "POST", "POST"])
        warm = self.requests[0]
        self.assertEqual(str(warm.url), "https://api.deepseek.com/models")
        self.assertFalse(warm.content)
        self.assertEqual(warm.headers["authorization"], "Bearer model-fixture")
        self.assertEqual(warm.headers["accept"], "application/json")
        self.assertEqual(len(self.clients), 1)
        self.assertFalse(self.clients[0].trust_env)
        self.assertFalse(self.clients[0].follow_redirects)
        self.assertEqual(len(set(self.loops)), 1)
        self.assertNotEqual(self.loops[0][1], get_ident())
        self.assertEqual(self.events, [("chunk", "听到。"), ("finish", "听到。")] * 2)

    def test_no_auto_warmup_and_idle_throttle(self):
        with patch.object(model, "monotonic", return_value=10) as clock:
            self.ask()
            clock.return_value = 29.9
            self.room.warm()
            self.assertEqual(self.methods, ["POST"])
            clock.return_value = 30
            self.room.warm()
            self.assertTrue(self.got_warm.wait(2))
            self.room.warm()
            self.ask()
            self.assertEqual(self.methods, ["POST", "GET", "POST"])

    def test_stalled_warmup_does_not_block_question_or_close(self):
        cancelled = Event()

        async def stalled():
            try:
                await asyncio.sleep(8)
            finally:
                cancelled.set()

        self.on_get = stalled
        start = time.monotonic()
        self.room.warm()
        self.assertTrue(self.got_warm.wait(2))
        self.ask()
        self.assertEqual(self.events[-1], ("finish", "听到。"))
        self.assertFalse(cancelled.is_set())
        self.room.close()
        self.assertTrue(self.room.wait_closed())
        self.assertTrue(cancelled.is_set())
        self.assertLess(time.monotonic() - start, 2)

    def test_connection_failure_does_not_replay_or_poison_session(self):
        async def fail():
            raise httpx.ConnectError("model-fixture")

        self.on_get = fail
        self.room.warm()
        self.assertTrue(self.got_warm.wait(2))
        self.on_post = fail
        with self.assertRaises(ERROR) as caught:
            self.ask()
        self.assertNotIn("model-fixture", str(caught.exception))
        self.on_post = None
        self.ask()
        self.assertEqual(self.methods, ["GET", "POST", "POST"])
        self.assertEqual(self.events, [("chunk", "听到。"), ("finish", "听到。")])

    def test_warm_redirect_never_followed_and_new_room_isolated(self):
        async def redirect():
            return httpx.Response(307, headers={"Location": "https://other.invalid/"})

        self.on_get = redirect
        self.room.warm()
        self.assertTrue(self.got_warm.wait(2))
        self.ask()
        self.room.close()
        self.room.warm()
        self.ask()
        self.assertTrue(self.room.wait_closed())
        self.assertEqual(self.methods, ["GET", "POST"])
        self.assertTrue(self.clients[0].is_closed)
        other = model.FlashSession()
        try:
            self.ask(room=other)
            self.assertEqual(self.methods, ["GET", "POST", "POST"])
            self.assertEqual(len(self.clients), 2)
            self.assertIsNot(self.loops[0][0], self.loops[-1][0])
        finally:
            other.close()
            self.assertTrue(other.wait_closed())

    def test_cancel_one_stream_and_close_other_in_flight(self):
        old = Event()
        first = Event()
        second = Event()
        streams = []

        async def stall():
            stream = Pieces(None, token("过期"), END, DONE)
            streams.append(stream)
            (first if len(streams) == 1 else second).set()
            return httpx.Response(200, stream=stream)

        self.on_post = stall
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self.ask, old)
            self.assertTrue(first.wait(2))
            b = pool.submit(self.ask)
            self.assertTrue(second.wait(2))
            old.set()
            a.result(timeout=1)
            self.assertFalse(b.done())
            self.room.close()
            b.result(timeout=1)
        self.assertTrue(self.room.wait_closed())
        self.assertEqual(len(streams), 2)
        self.assertTrue(all(s.closed for s in streams))
        self.assertFalse(self.events)

    def test_single_request_drains_http_tail_but_ignores_stalled_eof(self):
        eof = Event()

        class Body(httpx.AsyncByteStream):
            async def __aiter__(inner):
                yield token("结论。") + END + DONE
                eof.set()
                await asyncio.sleep(4)

        async def tail():
            return httpx.Response(200, stream=Body())

        self.on_post = tail
        start = time.monotonic()
        self.ask()
        self.assertTrue(eof.is_set())
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(self.events[-1], ("finish", "结论。"))
        self.assertEqual(self.methods, ["POST"])

    def test_close_from_stream_callback_suppresses_queued_finish(self):
        def close_on_chunk(kind, value):
            self.events.append((kind, value))
            self.room.close()

        model.run(None, (), "固定问题", [], [], False, Event(), close_on_chunk, channel=self.room)
        self.assertTrue(self.room.wait_closed())
        self.assertEqual(self.events, [("chunk", "听到。")])
        self.assertFalse(self.room._worker.is_alive())
