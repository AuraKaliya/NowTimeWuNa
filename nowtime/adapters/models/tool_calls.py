"""Cancellable responses from a session's selected model, with an optional window tool."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import wait
from contextlib import suppress
from threading import Event, Lock, Thread, current_thread
from time import monotonic

import httpx

from nowtime.application.conversation import awareness, turns
from nowtime.adapters.windows import foreground as desktop
from nowtime.application.modes import native_tools
from nowtime.adapters.models import compatible as providers
from nowtime.core.profiles import ProviderError

FLASH = providers.Provider(
    "DeepSeek", "https://api.deepseek.com", "deepseek-flash", "DEEPSEEK_API_KEY", True
)

_INSTRUCTION = """你是桌宠乌娜，正在与用户一起看屏幕。用用户的语言简短自然地回答。
优先处理最新话语。用户提问、要求暂停、闲聊或意图不确定时，直接回答或澄清。不输出 JSON。
只有用户明确要求你动手时才调用 act_window，每次最多提议一步。用户改口时放弃冲突的旧计划，按新要求重新判断。
动手前可简短说明打算，勿声称已完成。已执行的步骤仅代表已提交输入，结合最新帧核实结果再回答。
只从当前帧选控件和坐标，优先使用 id。已有勾选状态符合要求时不要再次点击。
不得操作禁用控件、填写隐私、提交、支付、删除、运行命令或绕过限制。不要朗读工具参数和拟输入文字。"""


def _tool(vision, files=False, commands=()):
    # Each request already binds a single snapshot. No model-supplied prior frame or handle.
    declaration = next(t for t in native_tools.tools(True, files=files, commands=commands)
                       if t["name"] == native_tools.ACT)
    params = declaration["parameters"]
    props = params["properties"]
    del props["ticket"]
    params["required"] = ["type"]
    declaration["description"] = "当前窗口的单步操作。点击用 id，输入用 id 和 text，按键用 key。"
    if vision:
        declaration["description"] += (
            "也可用 x,y 点击，x,y,steps 滚动或 x,y,to_x,to_y 拖动。"
            "坐标相对最新画面左上角按宽高归一为 0 到 1000。仅给出本步所需字段。"
        )
    else:
        props["type"]["enum"] = [kind for kind in props["type"]["enum"]
                                 if kind != "drag" and (files or kind not in ("scroll", "hscroll"))]
        for name in ("x", "y", "to_x", "to_y") + (() if files else ("steps",)):
            del props[name]
    if files:
        declaration["description"] += "后台选择文字必须给出编辑框 id。控件滚动用 id、steps。目标可用唯一的完整名称 target 代替 id。"
        props["type"]["enum"].append("check_activity")
        declaration["description"] += "只读复查用户活动只传 type=check_activity。"
        declaration["description"] += "资源管理器打开用 open 和 id，移动或复制用 move 或 copy、id 和目标文件夹 to_id。"
    return {"type": "function", "function": declaration}


def _payload(frame, history, question, dialogue, steps, operate, *, provider=FLASH, text_reply=False):
    if not question.strip():
        raise ValueError("请先说明想做什么。")
    if operate and provider == providers.LOCAL_VISION:
        raise ValueError("本机视觉模型只能回答问题。")
    if operate and (frame is None or frame.snapshot is None):
        raise ValueError("请先选择共享范围并开启操作权限。")
    if frame is None:
        messages = turns.conversation("乌娜", dialogue, question, text_reply=text_reply)
    else:
        # Reuse the shared timeline, including the optional previous thumbnail for comparisons.
        messages = awareness.messages(
            frame, history, question, dialogue, steps, "act" if operate else "chat", provider.vision
        )
        if text_reply:
            messages[0]["content"] = (
                awareness.RULES + "\n只能观察和对话，不能操作。根据画面回答，看不到就说明。"
            )
        if operate:
            messages[0]["content"] = awareness.RULES + "\n" + _INSTRUCTION
            if frame.autonomous:
                messages[0]["content"] += awareness.BACKGROUND
    if text_reply:
        messages[0]["content"] += "\n用文字回复，首句直接给出结论、观察或关键问题。"
    else:
        messages[0]["content"] += (
            "\n语音回答时，首句尽量用简短完整的口语，直接给出结论、观察或需要澄清的关键点。"
        )
    messages[0]["content"] += "不要用寒暄或填充句开头，不复述用户的问题。"
    body = {
        "model": provider.model,
        "messages": messages,
        "stream": True,
        "max_tokens": 1024,
    }
    if providers._endpoint(provider).host == "api.deepseek.com":
        body["thinking"] = {"type": "disabled"}
    if provider == providers.LOCAL_VISION and frame and frame.image:
        # The small VLM otherwise tends to ignore short formatting instructions
        # buried in the timeline before the visual tokens. Keep the full context.
        body["temperature"] = 0
        if len(question) <= 256:
            messages[-1]["content"].append({"type": "text", "text": "用户问题：" + question})
    if operate:
        active = frame.snapshot.activity
        from nowtime.application.ports.registry import resolve

        objects = resolve("actions").objects
        commands = tuple(key for cap in frame.snapshot.capabilities for key in objects.callable_commands(cap, active))
        body.update(tools=[_tool(bool(frame.image), frame.autonomous, commands)], tool_choice="auto")
    return body


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ProviderError("响应字段重复，已放弃本轮。")
    return obj


class _Reply:
    """Keep control arguments out of the speech stream, even across fragmented JSON."""

    def __init__(self, operate):
        self.operate = operate
        self.content = ""
        self.args = ""
        self.ident = None
        self.reason = None

    def add(self, packet):
        if "error" in packet:
            raise ProviderError("模型服务中断了回复，请稍后重试。")
        choices = packet["choices"]
        if choices == []:
            return ""
        if self.reason or len(choices) != 1 or choices[0].get("index", 0) != 0:
            raise ProviderError("模型返回了多个结果，已停止操作。")
        item = choices[0]
        self.reason = item.get("finish_reason")
        if self.reason not in (None, "stop", "tool_calls"):
            raise ProviderError("模型未正常完成本轮，已取消操作。")
        delta = item["delta"]
        if delta.get("server_tool_calls"):
            raise ProviderError("本次会话没有授权该工具。")
        calls = delta.get("tool_calls")
        if calls:
            if not self.operate or not isinstance(calls, list) or len(calls) != 1:
                raise ProviderError("只允许在授权窗口内执行单步操作。")
            self._arguments(calls[0])
        text = delta.get("content")
        if text is None:
            return ""
        if not isinstance(text, str) or len(self.content) + len(text) > 16000:
            raise ProviderError("回复内容异常，请缩短指令后重试。")
        self.content += text
        return text

    def _arguments(self, call):
        index = call["index"]
        if type(index) is not int or index != 0:
            raise ProviderError("一次只接受一个工具调用。")
        fn = call["function"]
        if self.ident is None:
            ident = call.get("id")
            if (
                not isinstance(ident, str)
                or not ident
                or len(ident) > 256
                or call.get("type") != "function"
                or fn.get("name") != native_tools.ACT
            ):
                raise ProviderError("工具名称或标识无效，已停止操作。")
            self.ident = ident
        elif call.get("id") or fn.get("name") or call.get("type") not in (None, "function"):
            raise ProviderError("一次只接受一个工具调用。")
        fragment = fn.get("arguments", "")
        if not isinstance(fragment, str) or len(self.args) + len(fragment) > 4096:
            raise ProviderError("工具参数过长或格式异常。")
        self.args += fragment

    def result(self, frame, steps):
        if self.reason == "stop" and self.ident is None and self.content.strip():
            return "finish", self.content.strip()
        if self.reason != "tool_calls" or self.ident is None or not self.operate:
            raise ProviderError("未收到完整的回复或工具调用，已停止。")
        action = json.loads(self.args, object_pairs_hook=_unique)
        if not isinstance(action, dict):
            raise ProviderError("仅接受一个动作对象。")
        snapshot = frame.snapshot
        if frame.autonomous and action == {"type": "check_activity"}:
            return "check_activity", None
        try:
            plan = turns.proposal(snapshot, action, autonomous=frame.autonomous)
        except desktop.ActionParameterError:
            raise
        except desktop.DesktopError as exc:
            raise ProviderError(str(exc)) from None
        if steps and plan.summary == steps[-1] and plan.action["type"] in ("type", "click", "drag", "move", "copy", "open"):
            raise ProviderError("刚执行过相同动作，请先核对窗口状态。")
        return "proposal", plan


def _client():
    return httpx.AsyncClient(
        timeout=httpx.Timeout(35.0, connect=8.0),
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=2, keepalive_expiry=30),
        trust_env=False,
        follow_redirects=False,
    )


class FlashSession:
    """A single room's direct HTTP pool. Only the private loop touches the client."""

    def __init__(self, provider=FLASH, *, text_reply=False, local_server=None):
        providers.validate(provider)
        if local_server and provider != providers.LOCAL_VISION:
            raise ProviderError("本机视觉与服务地址不匹配。")
        self.local_server = local_server
        self.provider = provider
        self.text_reply = text_reply
        self.closed = Event()
        self._ready = Event()
        self._lock = Lock()
        self._loop = None
        self._quit = asyncio.Event()
        self._client = None
        self._last = None
        self._warming = False
        self._running = 0
        self._tasks = set()
        self._worker = Thread(target=self._run, name="NowTime model pool", daemon=True)
        self._worker.start()

    def warm(self):
        """Optional non-blocking GET, once at start or after 20 seconds idle."""
        if self.provider != FLASH:
            return
        with self._lock:
            now = monotonic()
            if (
                self.closed.is_set()
                or self._warming
                or self._running
                or (self._last is not None and now - self._last < 20)
            ):
                return
            self._last = now
            self._warming = True
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._start_warm)

    def close(self):
        with self._lock:
            if not self.closed.is_set():
                self.closed.set()
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self._quit.set)

    def wait_closed(self, timeout=2):
        if self._worker is not current_thread():
            self._worker.join(timeout)
        return not self._worker.is_alive()

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception:
            # Never print transport exceptions with requests or credentials.
            pass
        finally:
            with self._lock:
                self._loop = None
                self._ready.set()

    async def _serve(self):
        async with _client() as client:
            with self._lock:
                if self.closed.is_set():
                    return
                self._loop = asyncio.get_running_loop()
                self._client = client
                if self._warming:
                    self._start_warm()
                self._ready.set()
            await self._quit.wait()
            tasks = list(self._tasks)
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._client = None

    def _start_warm(self):
        if not self.closed.is_set():
            task = asyncio.create_task(self._warm())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _warm(self):
        try:
            endpoint = providers._endpoint(FLASH).copy_with(path="/models")
            headers = {**providers._headers(FLASH), "Accept": "application/json"}
            async with asyncio.timeout(4):
                await self._client.get(endpoint, headers=headers)
        except (ProviderError, httpx.HTTPError, OSError):
            # Warm-up must neither block nor retry the actual inference.
            pass
        finally:
            with self._lock:
                self._warming = False

    async def _receive(self, body, reply, stop, post):
        if self.closed.is_set() or stop.is_set():
            return
        task = asyncio.current_task()
        self._tasks.add(task)
        with self._lock:
            self._running += 1
        try:
            await _receive(
                self._client,
                body,
                reply,
                stop,
                post,
                keep_alive=True,
                provider=self.provider,
                local_server=self.local_server,
            )
        finally:
            self._tasks.discard(task)
            with self._lock:
                self._last = monotonic()
                self._running -= 1

    def request(self, body, reply, stop, post):
        # Only the existing decision worker waits; the UI never joins this work.
        while not self._ready.wait(0.025):
            if stop.is_set() or self.closed.is_set():
                return
        with self._lock:
            if self.closed.is_set() or stop.is_set():
                return
            if self._loop is None or self._worker is current_thread():
                raise ProviderError("模型连接不可用，请重新开启双工。")
            self._last = monotonic()
            result = asyncio.run_coroutine_threadsafe(
                self._receive(body, reply, stop, post), self._loop
            )
        while not (self.closed.is_set() or stop.is_set()):
            if wait((result,), timeout=0.025).done:
                if not (result.cancelled() or self.closed.is_set() or stop.is_set()):
                    result.result()
                return
        if not self.closed.is_set():
            result.cancel()


async def _receive(
    client, body, reply, stop, post, *, keep_alive=False, provider=FLASH, local_server=None
):
    if stop.is_set():
        return
    headers = providers._headers(provider)
    payload = {"json": body}
    if local_server:
        # httpx pulls the body after establishing the connection. Validate
        # ownership again here, before exposing any user text or image bytes.
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        headers.update({"Content-Type": "application/json", "Content-Length": str(len(data))})

        async def guarded():
            local_server.ensure(stop)
            if stop.is_set():
                raise ProviderError("本机推理已取消。")
            yield data

        payload = {"content": guarded()}
    async with client.stream(
        "POST", providers._endpoint(provider), headers=headers, **payload
    ) as response:
        if not response.is_success:
            hint = {401: "请检查密钥。", 402: "请检查余额。", 429: "调用过于频繁。"}.get(
                response.status_code, "请检查模型权限及网络。"
            )
            raise ProviderError(f"模型服务返回 HTTP {response.status_code}。{hint}")
        if not reply.operate and "application/json" in response.headers.get("content-type", "").lower():
            raw = bytearray()
            async for part in response.aiter_bytes():
                if len(raw) + len(part) > 1024 * 1024:
                    raise ProviderError("回复过长。")
                raw.extend(part)
            data = json.loads(raw, object_pairs_hook=_unique)
            (choice,) = data["choices"]
            msg = choice["message"]
            if (
                not isinstance(msg, dict)
                or msg.get("tool_calls")
                or msg.get("function_call")
                or "error" in data
            ):
                raise ProviderError("只读回复格式无效。")
            text = reply.add({"choices": [{**choice, "delta": msg}]})
            if text and reply.reason == "stop" and not stop.is_set():
                post("chunk", text)
            return
        events = providers._events(response)
        async for line in events:
            if stop.is_set():
                return
            if line.strip() == "[DONE]":
                if keep_alive:
                    # Drain the terminating HTTP chunk so httpcore can reuse the socket.
                    # A server that holds the stream open must not delay the next turn.
                    with suppress(TimeoutError, httpx.HTTPError):
                        async with asyncio.timeout(0.05):
                            await anext(events, None)
                return
            text = reply.add(json.loads(line, object_pairs_hook=_unique))
            if text and not stop.is_set():
                post("chunk", text)
        raise ProviderError("模型回复流中断，未收到结束标记。")


async def _request(body, reply, stop, post):
    async with _client() as client:
        task = asyncio.create_task(_receive(client, body, reply, stop, post))
        while not stop.is_set():
            done, _ = await asyncio.wait({task}, timeout=0.04)
            if done:
                await task
                return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def run(
    frame,
    history,
    question,
    dialogue,
    steps,
    operate,
    stop: Event,
    post,
    *,
    channel: FlashSession | None = None,
):
    """Run on a worker thread. The caller owns the current turn, approval and actual execution."""

    def cancelled():
        return stop.is_set() or (channel is not None and channel.closed.is_set())

    # 自主操作先汇总模型文字，再依据本轮回执生成可显示、可朗读的回答。
    audit = bool(operate and frame and frame.autonomous)

    def deliver(kind, value):
        if not cancelled() and not (audit and kind == "chunk"):
            post(kind, value)

    if cancelled():
        return
    body = _payload(
        frame,
        history,
        question,
        dialogue,
        steps,
        operate,
        provider=channel.provider if channel else FLASH,
        text_reply=bool(channel and channel.text_reply),
    )
    if cancelled():
        return
    reply = _Reply(operate)
    try:
        if channel is None:
            asyncio.run(_request(body, reply, stop, deliver))
        else:
            channel.request(body, reply, stop, deliver)
        if cancelled():
            return
        try:
            kind, result = reply.result(frame, steps)
        except desktop.ActionParameterError as exc:
            if not frame.autonomous or cancelled():
                raise ProviderError(str(exc)) from None
            # 只纠正尚未发出的字段错误一次，超时或已提交的动作绝不重发。
            body["messages"].append({"role": "user", "content": f"未执行，请纠正字段。{exc}"})
            reply = _Reply(operate)
            if channel is None:
                asyncio.run(_request(body, reply, stop, deliver))
            else:
                channel.request(body, reply, stop, deliver)
            if cancelled():
                return
            try:
                kind, result = reply.result(frame, steps)
            except desktop.ActionParameterError as error:
                raise ProviderError(str(error)) from None
    except httpx.TimeoutException:
        raise ProviderError("模型响应超时，请稍后重试。") from None
    except (httpx.HTTPError, OSError):
        raise ProviderError("连接模型失败，请检查网络和证书。") from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise ProviderError("模型响应格式异常，已停止操作。") from None
    if audit and not cancelled():
        from nowtime.application.actions.evidence import advice_only, model_answer

        if kind == "proposal" and advice_only(question):
            raise ProviderError("本轮仅作说明，未执行操作。")
        if kind == "finish":
            result = model_answer(result, frame, steps, question)
            post("chunk", result)
    deliver(kind, result)
