"""Qwen Omni Realtime WebSocket messages. No network, capture or input privileges."""

from __future__ import annotations

import base64
import json
from collections import deque

Events = list[tuple[str, object]]
Packets = list[dict]
_TRANSCRIPT = "conversation.item.input_audio_transcription."
_BAD = "千问实时响应格式异常，已停止连接。"


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复字段")
    return obj


def _identifier(value):
    if not isinstance(value, str) or not value:
        raise ValueError("缺少标识")
    return value


class QwenCodec:
    """One instance per connection. Call only on the socket's event loop."""

    def __init__(self, instructions: str, tools: list[dict]):
        self._config = {
            "modalities": ["text"],
            "instructions": instructions,
            "audio": {
                "input": {"format": {"type": "pcm", "sample_rate": 16000}},
            },
            "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
        }
        if tools:
            self._config["tools"] = [{"type": "function", "function": t} for t in tools]
        self._tools = {t["name"] for t in tools}
        self._seq = 0
        self._created = self._ready = self._has_audio = False
        self._early_frame = None
        self._response = None
        self._pending = {}
        self._continue = False
        self._barrier = False
        self._asked = False
        self._retired_requests = 0
        self._seen_events = deque(maxlen=256)
        self._cancel_ids = deque(maxlen=32)
        self._responses = deque(maxlen=256)
        self._calls = deque(maxlen=256)
        self._retired_inputs = deque(maxlen=64)
        self._input_id = None
        self._confirmed = ""
        self._caption_type = ""

    def _packet(self, kind, **values):
        self._seq += 1
        return {"type": kind, "event_id": f"event_{self._seq}", **values}

    def setup(self) -> Packets:
        # The server speaks first. Never send media until session.updated.
        return []

    def audio(self, pcm16: bytes) -> Packets:
        if not self._ready or not pcm16:
            return []
        if len(pcm16) % 2:
            raise ValueError("输入音频必须是 16 位单声道 PCM。")
        result = [
            self._packet("input_audio_buffer.append", audio=base64.b64encode(pcm16).decode("ascii"))
        ]
        self._has_audio = True
        if self._early_frame:
            result.extend(self.video(self._early_frame))
            self._early_frame = None
        return result

    def video(self, jpeg: str) -> Packets:
        if not self._ready or not jpeg:
            return []
        if len(jpeg) > 256 * 1024:
            raise ValueError("千问单帧编码超过 256 KB，请缩小画面。")
        if not self._has_audio:
            self._early_frame = jpeg
            return []
        return [self._packet("input_image_buffer.append", image=jpeg)]

    def _generate(self):
        self._barrier = False
        self._asked = True
        return self._packet("response.create")

    def text(self, text: str) -> Packets:
        if not self._ready or not text.strip():
            return []
        # 键盘接管后，已开始的语音定稿不能替换新指令。
        if self._input_id:
            self._retired_inputs.append(self._input_id)
            self._input_id = None
            self._confirmed = ""
        result = self.interrupt()
        item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
        result.extend([self._packet("conversation.item.create", item=item), self._generate()])
        return result

    def _cancel(self):
        event = self._packet("response.cancel")
        self._cancel_ids.append(event["event_id"])
        return event

    def _output(self, call_id, result):
        return self._packet(
            "conversation.item.create",
            item={
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(
                    result, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ),
            },
        )

    def interrupt(self) -> Packets:
        # Do not clear the audio buffer: it already contains the beginning of the correction.
        packets = [self._cancel()] if self._response else []
        self._response = None
        if self._asked:
            self._retired_requests += 1
            self._asked = False
        self._barrier = True
        self._continue = False
        for call_id in self._pending:
            packets.append(
                self._output(
                    call_id, {"status": "interrupted", "message": "先检查当前界面，操作可能部分完成。"}
                )
            )
        self._pending.clear()
        return packets

    def result(self, call_id: str, name: str, result: dict) -> Packets:
        if self._pending.get(call_id) != name or not name:
            return []
        event = self._output(call_id, result)
        del self._pending[call_id]
        # Arguments can be complete slightly before the parent response ends.
        if self._pending or self._response:
            self._continue = True
            return [event]
        self._continue = False
        return [event, self._generate()]

    def _call(self, packet) -> Events:
        call_id = _identifier(packet["call_id"])
        if call_id in self._calls:
            return []
        name = _identifier(packet["name"])
        raw = packet["arguments"]
        if name not in self._tools or not isinstance(raw, str) or len(raw) > 8192:
            return [("error", "千问返回了未授权或异常的工具请求。")]
        args = json.loads(raw, object_pairs_hook=_object)
        if not isinstance(args, dict):
            return [("error", _BAD)]
        json.dumps(args, allow_nan=False)
        self._calls.append(call_id)
        self._pending[call_id] = name
        return [("call", (call_id, name, args))]

    def _transcription(self, packet) -> Events:
        item = packet.get("item_id")
        if item in self._retired_inputs or (self._input_id and item and item != self._input_id):
            return []
        final = packet["type"].endswith(".completed")
        # 'text' is a cumulative, stable prefix. 'stash' is a revisable hypothesis.
        value = packet.get("transcript" if final else "text", "")
        if not isinstance(value, str):
            return []
        delta = value.removeprefix(self._confirmed) if value.startswith(self._confirmed) else ""
        if final:
            if item:
                self._retired_inputs.append(item)
            self._confirmed = ""
            self._input_id = None
        elif delta:
            self._confirmed = value
        events = [("heard", delta)] if delta else []
        if final:
            events.append(("heard_end", value))
        elif isinstance(packet.get("stash"), str) and packet["stash"]:
            events.append(("heard_preview", packet["stash"]))
        return events

    def _ended(self, response) -> Events:
        self._response = None
        if response["status"] != "completed":
            events = self._drop()
            if response["status"] == "failed":
                events.append(("error", "千问生成失败，请检查模型和服务额度。"))
            return events
        events = []
        for item in response.get("output", []):
            if item.get("type") == "function_call" and item.get("status") == "completed":
                events.extend(self._call(item))
        if not self._pending:
            if self._continue:
                self._continue = False
                events.append(("send", self._generate()))
            elif not events:
                events.append(("turn_end", True))
        return events

    def _drop(self) -> Events:
        ids = list(self._pending)
        events = [("interrupted", True)]
        if ids:
            events.append(("cancel_calls", ids))
        events.extend(("send", p) for p in self.interrupt())
        return events

    def receive(self, packet: dict) -> Events:
        try:
            return self._receive(packet)
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return [("error", _BAD)]

    def _receive(self, packet) -> Events:
        t = packet["type"]
        # 必须在允许打开麦克风前确认输出类型。运行中协议变化也立即中止。
        if t == "session.updated" and packet.get("session", {}).get("modalities") != ["text"]:
            return [("error", "千问未确认纯文字输出，本次连接已停止。")]
        parts = [packet.get("part") or {}, packet.get("item") or {}]
        for item in packet.get("response", {}).get("output", []):
            parts.append(item)
            parts.extend(item.get("content", []))
        if t.startswith(("response.audio", "response.output_audio")) or any(
            part.get("type") in ("audio", "output_audio") for part in parts
        ):
            return [("error", "实时服务返回了未请求的音频，本次连接已停止。")]
        event_id = packet.get("event_id")
        if isinstance(event_id, str) and event_id:
            if event_id in self._seen_events:
                return []
            self._seen_events.append(event_id)
        if t == "error":
            # A response can finish while our cancel travels to the server.
            if packet.get("error", {}).get("event_id") in self._cancel_ids:
                return []
            return [("error", "千问实时请求未成功，请检查地域、工作空间、模型及额度。")]
        if t == "session.created" and not self._created:
            self._created = True
            return [("send", self._packet("session.update", session=self._config))]
        if t == "session.updated" and self._created and not self._ready:
            self._ready = True
            return [("ready", True)]
        if not self._ready:
            return []
        if t == "input_audio_buffer.speech_started":
            item = packet.get("item_id")
            if item and (item == self._input_id or item in self._retired_inputs):
                return []
            if self._input_id:
                self._retired_inputs.append(self._input_id)
            self._input_id = item
            self._confirmed = ""
            events = self._drop() if self._response or self._pending or self._asked else []
            self._barrier = True
            return events + [("speech_start", True)]
        if t == "input_audio_buffer.speech_stopped":
            if packet.get("item_id") in self._retired_inputs or (self._input_id and packet.get("item_id", self._input_id) != self._input_id):
                return []
            self._barrier = False
            return [("speech_end", True)]
        if t == "input_audio_buffer.committed":
            self._has_audio = False
            return []
        if t in (_TRANSCRIPT + "delta", _TRANSCRIPT + "completed"):
            return self._transcription(packet)
        if t == "response.created":
            rid = _identifier(packet["response"]["id"])
            if rid in self._responses:
                return []
            self._responses.append(rid)
            if self._retired_requests or self._barrier:
                self._retired_requests = max(0, self._retired_requests - 1)
                return [("send", self._cancel())]
            self._asked = False
            self._response = rid
            self._caption_type = ""
            return []
        if not self._response:
            return []
        if t == "response.done":
            response = packet["response"]
            return self._ended(response) if response.get("id") == self._response else []
        if packet.get("response_id") != self._response:
            return []
        if t == "response.text.delta":
            delta = packet.get("delta")
            if isinstance(delta, str) and delta and self._caption_type in ("", t):
                self._caption_type = t
                return [("caption", delta)]
        if t == "response.text.done":
            if self._caption_type == t.removesuffix("done") + "delta":
                self._caption_type = ""
                return [("caption_end", True)]
        if t == "response.function_call_arguments.done":
            return self._call(packet)
        return []
