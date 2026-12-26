"""OpenAI-compatible Chat Completions. Run stream() on a worker thread."""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import ssl
from collections.abc import AsyncIterator, Iterator
from threading import Event

import httpx

from nowtime.core.profiles import Provider, ProviderError, TransientProviderError


from nowtime.core.profiles import LOCAL_VISION

PRESETS = [
    Provider("DeepSeek", "https://api.deepseek.com", "deepseek-flash", "DEEPSEEK_API_KEY", True),
    Provider("OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini", "OPENAI_API_KEY", True),
    Provider("Ollama", "http://127.0.0.1:11434/v1", "qwen3:8b", ""),
]

_PINNED = {"DEEPSEEK_API_KEY": "api.deepseek.com", "OPENAI_API_KEY": "api.openai.com"}
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _endpoint(provider: Provider) -> httpx.URL:
    fields = (provider.name, provider.base_url, provider.model, provider.key_env)
    if not all(isinstance(field, str) for field in fields) or not isinstance(provider.vision, bool):
        raise ProviderError("模型服务配置格式有误，请检查文本字段与视觉开关。")
    base = provider.base_url.strip().rstrip("/")
    if not provider.name.strip() or not provider.model.strip():
        raise ProviderError("请填写服务名称和模型 ID。")
    if not base or re.search(r"[\s\\?#@\x00-\x1f]", base):
        raise ProviderError("请填写服务的基础地址，移除凭据、空格和查询参数。")
    try:
        url = httpx.URL(base if base.endswith("/chat/completions") else base + "/chat/completions")
    except (httpx.InvalidURL, ValueError):
        raise ProviderError("服务地址格式无效。") from None
    if not url.host or not (url.scheme == "https" or (url.scheme == "http" and url.host in _LOOPBACK)):
        raise ProviderError("远程服务需使用 HTTPS，本机服务可使用 http://127.0.0.1。")
    env = provider.key_env.strip()
    if env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", env):
        raise ProviderError("密钥栏请填写环境变量名，请勿粘贴实际密钥。")
    if env.upper() in {"GOOGLE_API_KEY", "GEMINI_API_KEY", "DASHSCOPE_API_KEY"}:
        raise ProviderError("原生音视频密钥仅可用于对应的实时服务。")
    host = _PINNED.get(env.upper())
    if host and (url.host != host or url.scheme != "https" or url.port not in (None, 443)):
        raise ProviderError(f"{env.upper()} 仅可用于 https://{host}，请为其他服务另设变量。")
    if not env and url.host in _PINNED.values():
        raise ProviderError("官方服务需要密钥环境变量。")
    return url


def validate(provider: Provider) -> None:
    """Check a settings edit without reading a key or accessing the network."""
    _endpoint(provider)


def _headers(provider: Provider) -> dict[str, str]:
    env = provider.key_env.strip()
    headers = {"Accept": "text/event-stream"}
    if env:
        key = os.getenv(env, "").strip()
        if not key:
            raise ProviderError("未找到密钥环境变量。请在系统中设置后重启 NowTime。")
        if not re.fullmatch(r"[!-~]+", key):
            raise ProviderError("密钥含有无效字符，请检查环境变量。")
        headers["Authorization"] = "Bearer " + key
    return headers


def check_credentials(provider):
    """验证凭据可用性，界面无需接触请求头。"""
    _headers(provider)


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    # HTTP packet boundaries, UTF-8 code points and SSE records need not align.
    fields = []
    size = 0
    response.encoding = "utf-8"
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))
            size += len(line)
            if size > 1024 * 1024:
                raise ProviderError("单个响应片段过长。")
        elif not line and fields:
            yield "\n".join(fields)
            fields.clear()
            size = 0
    if fields:
        yield "\n".join(fields)


def _choice(data: dict) -> tuple[str, bool]:
    if "error" in data:
        raise ProviderError("服务中断了回复，请检查模型和账户状态。")
    choices = data["choices"]
    if not choices:  # usage-only chunks
        return "", False
    item = choices[0]
    reason = item.get("finish_reason")
    if reason == "length":
        raise ProviderError("回复已被截断，请缩短上下文或问题。")
    if reason and reason != "stop":
        raise ProviderError("模型未正常完成回复，请调整提问或模型。")
    # Never pass reasoning_content, tool calls, or internal fields to TTS / the action parser.
    message = item.get("delta") or item.get("message") or {}
    text = message.get("content") or ""
    if not isinstance(text, str):
        raise ProviderError("服务未返回文本。")
    return text, reason == "stop"


async def _request(provider: Provider, messages: list[dict]) -> AsyncIterator[str]:
    url = _endpoint(provider)
    if not provider.vision and any(
        isinstance(m.get("content"), list)
        and any(part.get("type") == "image_url" for part in m["content"])
        for m in messages
    ):
        raise ProviderError("当前模型未启用视觉输入。")
    payload = {"model": provider.model.strip(), "messages": messages, "stream": True}
    if url.host == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    timeout = httpx.Timeout(60.0, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        async with client.stream("POST", url, json=payload, headers=_headers(provider)) as response:
            if not response.is_success:
                hints = {
                    400: "请检查模型 ID、对话长度和图片支持。",
                    401: "请检查密钥。",
                    402: "请检查账户余额。",
                    403: "请检查模型访问权限。",
                    404: "请检查基础地址和模型 ID。",
                    429: "请求过于频繁或额度不足。",
                }
                hint = hints.get(response.status_code, "请检查服务地址和可用性。")
                error = TransientProviderError if response.status_code in (500, 502, 503, 504) else ProviderError
                raise error(f"服务返回 HTTP {response.status_code}。{hint}")
            if "application/json" in response.headers.get("content-type", ""):
                # Some compatible servers ignore the streaming flag.
                text, _ = _choice(json.loads(await response.aread()))
                if text.strip():
                    yield text
                    return
                raise ProviderError("模型没有返回可显示的文字。")
            complete = received_text = False
            async for event in _events(response):
                if event.strip() == "[DONE]":
                    complete = True
                    break
                text, stopped = _choice(json.loads(event))
                if text:
                    yield text
                    received_text |= bool(text.strip())
                complete |= stopped
            if not complete:
                raise TransientProviderError("回复流意外中断，未收到完成标记。")
            if not received_text:
                raise ProviderError("模型没有返回可显示的文字。")


async def _pull(source: AsyncIterator[str], cancel: Event) -> str | None:
    # Cancellation must interrupt even a slow first byte or a stalled server.
    future = asyncio.ensure_future(anext(source, None))
    while not cancel.is_set():
        done, _ = await asyncio.wait({future}, timeout=0.08)
        if done:
            return future.result()
    future.cancel()
    await asyncio.gather(future, return_exceptions=True)
    return None


def _temporary_disconnect(exc):
    """识别连接中断。HTTP 客户端可能将证书和域名错误也包装为连接失败。"""
    if isinstance(exc, httpx.RemoteProtocolError):
        return any(word in str(exc).lower() for word in ("disconnected", "closed connection", "incomplete"))
    if not isinstance(exc, (httpx.NetworkError, ConnectionError, TimeoutError)):
        return False
    cause = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return False
        if isinstance(cause, socket.gaierror) and cause.errno != socket.EAI_AGAIN:
            return False
        cause = cause.__cause__
    return True


def stream(provider: Provider, messages: list[dict], cancel: Event) -> Iterator[str]:
    """Yield only assistant text. Discard the turn on cancellation or ProviderError."""
    if cancel.is_set():
        return
    source = _request(provider, messages)
    try:
        with asyncio.Runner() as runner:
            try:
                while not cancel.is_set():
                    text = runner.run(_pull(source, cancel))
                    if text is None or cancel.is_set():
                        return
                    yield text
            finally:
                runner.run(source.aclose())
    except httpx.TimeoutException:
        raise TransientProviderError("模型服务超时，请稍后重试。") from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        error = TransientProviderError if _temporary_disconnect(exc) else ProviderError
        raise error("无法连接模型服务，请检查网络、证书和地址。") from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise ProviderError("响应格式异常，请确认服务支持 Chat Completions。") from None
