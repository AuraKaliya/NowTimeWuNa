"""Live model profiles and the Gemini Live Interactions wire format (v1beta)."""

from __future__ import annotations

import base64
import json
import os
import re
import winreg
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image


class LiveError(ValueError):
    """User-visible diagnostic. Never include arbitrary server data."""


def setting(name):
    # Windows broadcasts environment changes to Explorer, not to existing pets.
    if name in os.environ:
        return os.environ[name].strip()
    for hive, path in [
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ]:
        try:
            with winreg.OpenKey(hive, path) as key:
                value, _ = winreg.QueryValueEx(key, name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        except OSError:
            pass
    return ""


class Access:
    """Entered in the connection dialog, never included in Settings or diagnostics."""

    __slots__ = ("key", "workspace", "owner")

    def __init__(self, owner, key, workspace):
        self.owner = owner
        self.key = key
        self.workspace = workspace

    def clear(self):
        self.key = self.workspace = ""


@dataclass(frozen=True)
class Engine:
    name: str
    model: str
    region: str = ""
    voice: str = "Fola"
    access: Access | None = field(default=None, compare=False, repr=False)

    @property
    def duplex(self):
        return self.model == "gemini-live-duplex-1"

    @property
    def workspace(self):
        return self.model.startswith("qwen3.8-")

    @property
    def key(self):
        return "DASHSCOPE_API_KEY" if self.region else "GEMINI_API_KEY"

    def endpoint(self):
        if self not in ENGINES or (self.access and self.access.owner != self):
            raise LiveError("请重新选择实时模型。")
        if not self.region:
            return "wss://generativelanguage.googleapis.com/v1beta/interactions/live"
        if self.workspace:
            workspace = (self.access and self.access.workspace) or setting("DASHSCOPE_WORKSPACE_ID")
            if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", workspace):
                raise LiveError("请设置 DASHSCOPE_WORKSPACE_ID，或使用千问 3.5。")
            host = f"{workspace}.{self.region}.maas.aliyuncs.com"
        else:
            host = (
                "dashscope.aliyuncs.com"
                if self.region == "cn-beijing"
                else "dashscope-intl.aliyuncs.com"
            )
        return f"wss://{host}/api-ws/v1/realtime?model={self.model}"

    def connection(self):
        uri = self.endpoint()
        secret = (self.access and self.access.key) or setting(self.key)
        if not secret and not self.region:
            secret = setting("GOOGLE_API_KEY")
        if not re.fullmatch("[!-~]{1,4096}", secret):
            raise LiveError(f"请填入本次密钥，或设置 Windows 环境变量 {self.key}。")
        return uri, (
            {"Authorization": "Bearer " + secret} if self.region else {"x-goog-api-key": secret}
        )

    def protocol(self, instructions, tools):
        if self.region:
            from nowtime.adapters.models.live.qwen import QwenCodec

            return QwenCodec(self.model, self.voice, instructions, tools)
        return GeminiCodec(self.model, self.voice, instructions, tools)


ENGINES = (
    Engine("Gemini Live Duplex 1 · 原生重叠对话", "gemini-live-duplex-1"),
    Engine("千问 3.8 Omni · 北京", "qwen3.8-omni-flash-realtime", "cn-beijing", "Tina"),
    Engine("千问 3.8 Omni · 新加坡", "qwen3.8-omni-flash-realtime", "ap-southeast-1", "Tina"),
    Engine("千问 3.5 Omni Plus · 北京", "qwen3.5-omni-plus-realtime", "cn-beijing", "Tina"),
    Engine("千问 3.5 Omni Plus · 新加坡", "qwen3.5-omni-plus-realtime", "ap-southeast-1", "Tina"),
    Engine("Gemini Live 1 · 多语言轮流对话", "gemini-live-1"),
)


def video_image(encoded: str) -> str:
    """Fit both video protocols without filling the realtime channel with one large image."""
    budget = 185 * 1024
    data = base64.b64decode(encoded, validate=True)
    with Image.open(BytesIO(data), formats=["JPEG"]) as image:
        if len(data) <= budget and max(image.size) <= 1280 and min(image.size) <= 720:
            return encoded
        im = image.convert("RGB")
        for edge, quality in [(1280, 81), (1080, 73), (900, 66), (640, 52), (480, 40)]:
            size = (edge, edge * 9 // 16)
            im.thumbnail(size if im.width >= im.height else size[::-1], Image.Resampling.BILINEAR)
            out = BytesIO()
            im.save(out, "JPEG", quality=quality)
            if out.tell() <= budget:
                return base64.b64encode(out.getvalue()).decode("ascii")
    raise LiveError("无法压缩当前画面，请选择较小的窗口。")


class GeminiCodec:
    def __init__(self, model, voice, instructions, tools):
        self.model = model
        self.duplex = model == "gemini-live-duplex-1"
        self.voice = voice
        self.instructions = instructions
        self.tools = tools
        self.sources = {}
        self.interaction_id = None

    def setup(self):
        msg = {
            "event_type": "interaction.create",
            "model": self.model,
            "store": False,
            "system_instruction": self.instructions,
            "generation_config": {
                "thinking_level": "low",
                "speech_config": [{"voice": self.voice}],
                "audio_config": {"input_stream": "audio/pcm;rate=16000"},
            },
        }
        if not self.duplex:
            msg["generation_config"]["speech_config"][0]["language"] = "zh-Hans"
        if self.tools:
            msg["tools"] = [dict(fn, type="function") for fn in self.tools]
        return [msg]

    def resume(self):
        self.sources.clear()
        return [{"event_type": "interaction.connect", "id": self.interaction_id}]

    def audio(self, pcm):
        return [{"event_type": "input.audio.append", "data": base64.b64encode(pcm).decode("ascii")}]

    def video(self, jpeg):
        return [{"event_type": "input.video.append", "mime_type": "image/jpeg", "data": jpeg}]

    def text(self, text):
        if self.duplex:
            raise LiveError("该模型仅支持语音改口。")
        return [{"event_type": "input", "content": [{"type": "text", "text": text}]}]

    def interrupt(self):
        # interaction.cancel would terminate the session. Audio stays live on interruption.
        return []

    def result(self, call_id, name, result):
        return [
            {
                "event_type": "function_result",
                "name": name,
                "call_id": call_id,
                "is_error": bool(result.get("error")),
                "result": result,
            }
        ]

    def receive(self, p):
        kind = p.get("event_type", "")
        if kind == "interaction.created":
            self.interaction_id = p.get("interaction_id")
            if not isinstance(self.interaction_id, str) or not self.interaction_id.strip():
                raise LiveError("模型未确认会话编号。")
            return [("ready", True)]
        if kind == "interaction.connected":
            return [("ready", True)]
        if kind == "interaction.requires_reconnection":
            return [("drain", True)]
        if kind in ("interaction.cancelled", "interaction.completed"):
            return [("ended", True)]
        if kind == "output.audio.start":
            if p.get("mime_type") and not re.fullmatch(
                r"audio/pcm\s*;\s*rate=24000", p["mime_type"], re.I
            ):
                raise LiveError("模型返回的音频采样率不受支持。")
        if kind == "output.audio.append" and p.get("data"):
            pcm = base64.b64decode(p["data"], validate=True)
            if len(pcm) % 2:
                raise LiveError("音频帧格式错误。")
            return [("audio", pcm)]
        if kind == "output.interrupted":
            return [("interrupted", True)]
        if kind.startswith("output.transcript."):
            ident = p.get("transcript_id")
            if kind.endswith(".start"):
                if len(self.sources) > 32:
                    self.sources.clear()
                self.sources[ident] = p.get("source", "model")
            who = self.sources.get(ident, p.get("source", "model"))
            channel = "heard" if who == "user" else "caption"
            if kind.endswith(".stop"):
                self.sources.pop(ident, None)
                return [(channel + "_end", True)]
            if kind.endswith(".delta") and isinstance(p.get("text"), str):
                if p.get("transcription_type") == "interim":
                    return [(channel + "_preview", p["text"])]
                return [(channel, p["text"])]
        if kind == "function_call":
            args = p.get("arguments", {})
            if isinstance(args, str):
                args = json.loads(args)
            return [("call", (p.get("call_id"), p.get("name"), args))]
        if kind == "interaction.status_update":
            if p.get("status") == "idle":
                return [("turn_end", True)]
            if p.get("status") in ("failed", "completed", "cancelled"):
                return [("ended", True)]
        if kind == "error":
            err = p.get("error") or {}
            code = str(err.get("code", "")) if isinstance(err, dict) else ""
            code = {
                "PERMISSION_DENIED": "403",
                "UNAUTHENTICATED": "401",
                "RESOURCE_EXHAUSTED": "429",
                "INVALID_ARGUMENT": "400",
            }.get(code, code)
            reason = {
                "401": "请检查 Gemini 密钥。",
                "403": "请检查服务地区和模型访问权限。",
                "429": "请检查配额与并发上限。",
                "400": "请检查模型版本、密钥和实时接口配置。",
            }.get(code, "请检查密钥、模型权限及配额。")
            return [("error", "Gemini 实时请求失败。" + reason)]
        return []
