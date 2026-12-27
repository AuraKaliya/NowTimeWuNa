"""Protocol fixtures only. Never connect to a host or open an audio device."""

import base64
import json
import unittest

from nowtime.adapters.models.live.qwen import QwenCodec

TOOL = {
    "name": "inspect",
    "description": "读取当前窗口",
    "parameters": {"type": "object", "properties": {}},
}
TOOL_RESPONSE = {
    "type": "response.function_call_arguments.done",
    "response_id": "r1",
    "name": "inspect",
    "arguments": " {}",
    "call_id": "c1",
}
TRANSCRIPT = "conversation.item.input_audio_transcription."
PCM = b"\x00\x00" * 320


def codec(tools=None):
    return QwenCodec("先核对当前画面。", [TOOL] if tools is None else tools)


def created(rid="r1"):
    return {"type": "response.created", "response": {"id": rid, "status": "in_progress"}}


def ended(rid="r1", status="completed", **values):
    return {"type": "response.done", "response": {"id": rid, "status": status, **values}}


def chunk(rid="r1", **values):
    return {"type": "response.text.delta", "response_id": rid, "delta": "文字", **values}



def configure(c):
    request = c.receive({"type": "session.created"})[0][1]["session"]
    c.receive({"type": "session.updated", "session": {"modalities": ["text"]}})
    return request


class QwenTests(unittest.TestCase):
    def setUp(self):
        self.c = codec()
        configure(self.c)

    def test_handshake_and_format(self):
        c = codec()
        self.assertEqual(c.setup(), [])
        self.assertEqual(c.receive({"type": "session.updated", "session": {"modalities": ["text"]}}), [])
        self.assertEqual(c.audio(PCM), [])
        self.assertEqual(c.video("jpeg"), [])
        self.assertEqual(c.text("发送"), [])
        kind, message = c.receive({"type": "session.created"})[0]
        self.assertEqual(kind, "send")
        self.assertEqual(message["type"], "session.update")
        config = message["session"]
        self.assertEqual(config["tools"], [{"type": "function", "function": TOOL}])
        self.assertEqual(config["audio"]["input"]["format"]["sample_rate"], 16000)
        self.assertEqual(config["modalities"], ["text"])
        self.assertNotIn("output", config["audio"])
        self.assertNotIn("voice", config)
        self.assertEqual(config["input_audio_transcription"]["model"], "qwen3-asr-flash-realtime")
        self.assertEqual(c.audio(PCM), [])
        self.assertEqual(c.receive({"type": "session.created"}), [])
        self.assertEqual(c.receive({"type": "session.updated", "session": {"modalities": ["text"]}}), [("ready", True)])
        self.assertEqual(c.receive({"type": "session.updated", "session": {"modalities": ["text"]}}), [])
        self.assertEqual(c.receive({"type": "other.unrelated"}), [])
        self.assertEqual(len(c.audio(PCM)), 1)
        self.assertNotIn("tools", configure(codec(tools=[])))

    def test_reject_audio_or_missing_confirmation_before_upload(self):
        for modalities in (None, [], ["audio"], ["audio", "text"]):
            c = codec()
            c.receive({"type": "session.created"})
            reply = c.receive({"type": "session.updated", "session": {"modalities": modalities}})
            self.assertEqual(reply[0][0], "error")
            self.assertFalse(c.audio(PCM))
        for kind in ("response.audio.delta", "response.audio_transcript.delta", "response.output_audio.done"):
            self.assertEqual(self.c.receive({"type": kind})[0][0], "error")


    def test_reject_embedded_audio_before_any_tool(self):
        self.c.receive(created())
        response = ended(output=[{"type": "message", "content": [{"type": "audio"}]}, TOOL_RESPONSE])
        self.assertEqual([k for k, _ in self.c.receive(response)], ["error"])

    def test_keyboard_retires_inflight_audio_transcription(self):
        self.c.receive({"type": "input_audio_buffer.speech_started", "item_id": "first"})
        self.c.text("新的要求")
        old = {"type": TRANSCRIPT + "completed", "item_id": "first", "transcript": "旧要求"}
        self.assertFalse(self.c.receive(old))
        self.assertFalse(self.c.receive({"type": "input_audio_buffer.speech_stopped", "item_id": "first"}))

    def test_stream_starts_with_audio_and_drops_old_buffered_frame(self):
        c = self.c
        for frame in ("frame-a", "frame-b"):
            self.assertEqual(c.video(frame), [])
        pcm, image = c.audio(PCM)
        self.assertEqual(pcm["type"], "input_audio_buffer.append")
        self.assertEqual(base64.b64decode(pcm["audio"]), PCM)
        self.assertEqual(image["type"], "input_image_buffer.append")
        self.assertEqual(image["image"], "frame-b")
        self.assertNotEqual(image["event_id"], pcm["event_id"])
        self.assertEqual(c.video("frame-c")[0]["image"], "frame-c")
        c.receive({"type": "input_audio_buffer.committed"})
        self.assertEqual(c.video("frame-d"), [])
        self.assertEqual(c.audio(PCM)[1]["image"], "frame-d")
        with self.assertRaises(ValueError):
            c.video("x" * (256 * 1024 + 1))
        with self.assertRaises(ValueError):
            c.audio(b"x")

    def test_streams_are_independent(self):
        c = self.c
        c.receive(created())
        self.assertEqual(c.audio(PCM)[0]["type"], "input_audio_buffer.append")
        self.assertEqual(c.video("jpeg")[0]["type"], "input_image_buffer.append")
        for text in ["在", "这里。"]:
            self.assertEqual(
                c.receive(
                    {"type": "response.text.delta", "response_id": "r1", "delta": text}
                ),
                [("caption", text)],
            )
        self.assertEqual(c.receive(ended()), [("turn_end", True)])
        self.assertEqual(c.receive(chunk()), [])
        self.assertEqual(c.receive(ended()), [])

    def test_duplex_barge_in_and_late_packets(self):
        c = self.c
        c.receive(created())
        c.receive(TOOL_RESPONSE)
        start = {"type": "input_audio_buffer.speech_started", "item_id": "u1"}
        events = c.receive(start)
        self.assertIn(("speech_start", True), events)
        self.assertIn(("interrupted", True), events)
        self.assertIn(("cancel_calls", ["c1"]), events)
        outgoing = [p for kind, p in events if kind == "send"]
        self.assertEqual([p["type"] for p in outgoing], ["response.cancel", "conversation.item.create"])
        self.assertEqual(json.loads(outgoing[1]["item"]["output"])["status"], "interrupted")
        self.assertEqual(c.receive(start), [])
        self.assertEqual(c.result("c1", "inspect", {}), [])
        self.assertEqual(c.interrupt(), [])
        self.assertEqual(c.receive(created()), [])
        self.assertEqual(
            c.receive({"type": "input_audio_buffer.speech_stopped", "item_id": "u1"}),
            [("speech_end", True)],
        )
        c.receive(created("r2"))
        self.assertEqual(c.receive(ended()), [])
        self.assertEqual(c.receive(chunk()), [])
        self.assertEqual(c.receive(dict(TOOL_RESPONSE, call_id="late")), [])
        self.assertEqual(c.receive(chunk("r2")), [("caption", "文字")])
        self.assertEqual(c.receive(ended("r2")), [("turn_end", True)])

    def test_safe_error_and_cancel_race(self):
        c = self.c
        c.receive(created())
        cancel = c.interrupt()[0]
        err = {"type": "error", "error": {"message": "private transcript"}}
        self.assertNotIn("private", str(c.receive(err)))
        self.assertEqual(c.receive(err)[0][0], "error")
        err["error"]["event_id"] = cancel["event_id"]
        self.assertEqual(c.receive(err), [])
        self.assertEqual(c.receive(chunk()), [])
        c.text("继续")
        c.receive(created("r2"))
        self.assertEqual(c.receive({"type": "response.audio.delta", "response_id": "r2"})[0][0], "error")

    def test_typed_correction_before_first_byte(self):
        c = self.c
        msg, generate = c.text("继续")
        self.assertEqual(msg["item"]["content"], [{"type": "input_text", "text": "继续"}])
        self.assertEqual(msg["item"]["role"], "user")
        self.assertEqual(generate["type"], "response.create")
        c.text("只看")
        self.assertEqual(c.receive(created())[0][1]["type"], "response.cancel")
        self.assertEqual(c.receive(chunk()), [])
        c.receive(created("r2"))
        self.assertEqual(c.receive(chunk("r2")), [("caption", "文字")])
        self.assertEqual(
            [p["type"] for p in c.text("重来")],
            ["response.cancel", "conversation.item.create", "response.create"],
        )

    def test_cumulative_stable_input_and_final(self):
        c = self.c
        c.receive({"type": "input_audio_buffer.speech_started", "item_id": "u1"})
        packet = {"type": TRANSCRIPT + "delta", "item_id": "u1"}
        for text, stash, expected in [
            ("", "改错", ""),
            ("改", "成一", "改"),
            ("改", "成两", ""),
            ("改成", "两行", "成"),
        ]:
            events = c.receive(dict(packet, text=text, stash=stash))
            stable = [("heard", expected)] if expected else []
            self.assertEqual(events, stable + [("heard_preview", stash)])
        last = {"type": TRANSCRIPT + "completed", "item_id": "u1", "transcript": "改成两行"}
        self.assertEqual(c.receive(last), [("heard", "两行"), ("heard_end", "改成两行")])
        self.assertEqual(c.receive(last), [])
        self.assertEqual(c.receive(dict(packet, text="旧内容")), [])

    def test_end_of_already_stable_command_is_not_lost(self):
        c = self.c
        c.receive({"type": "input_audio_buffer.speech_started", "item_id": "u2"})
        self.assertEqual(c.receive({"type": "input_audio_buffer.speech_stopped", "item_id": "old"}), [])
        self.assertEqual(
            c.receive({"type": TRANSCRIPT + "delta", "item_id": "u2", "text": "结束共享"}),
            [("heard", "结束共享")],
        )
        final = {"type": TRANSCRIPT + "completed", "item_id": "u2", "transcript": "结束共享"}
        self.assertEqual(c.receive(final), [("heard_end", "结束共享")])
        self.assertEqual(c.receive(final), [])
        self.assertEqual(
            c.receive({"type": TRANSCRIPT + "completed", "item_id": "u3", "transcript": ""}),
            [("heard_end", "")],
        )

    def test_text_replay_and_caption_end(self):
        c = self.c
        c.receive(created())
        media = chunk(event_id="text-packet")
        self.assertEqual(c.receive(media), [("caption", "文字")])
        self.assertEqual(c.receive(media), [])
        start = {"type": "response.text.delta", "response_id": "r1", "delta": "按钮"}
        self.assertEqual(c.receive(start), [("caption", "按钮")])
        finish = {"type": "response.text.done", "response_id": "r1", "transcript": "按钮"}
        self.assertEqual(c.receive(finish), [("caption_end", True)])
        self.assertEqual(c.receive(finish), [])

    def test_tools_get_one_result_and_one_continuation(self):
        c = self.c
        c.receive(created())
        self.assertEqual(
            c.receive(dict(TOOL_RESPONSE, type="response.function_call_arguments.delta")), []
        )
        self.assertEqual(c.receive(TOOL_RESPONSE), [("call", ("c1", "inspect", {}))])
        self.assertEqual(c.receive(TOOL_RESPONSE), [])
        self.assertEqual(c.result("c1", "different", {}), [])
        self.assertEqual(c.receive(ended()), [])
        output, generate = c.result("c1", "inspect", {"title": "测试"})
        self.assertEqual(output["type"], "conversation.item.create")
        self.assertEqual(output["item"]["type"], "function_call_output")
        self.assertEqual(output["item"]["call_id"], "c1")
        self.assertEqual(json.loads(output["item"]["output"]), {"title": "测试"})
        self.assertEqual(generate["type"], "response.create")
        self.assertEqual(c.result("c1", "inspect", {}), [])

    def test_tool_result_before_parent_finished(self):
        c = self.c
        c.receive(created())
        c.receive(TOOL_RESPONSE)
        self.assertEqual(len(c.result("c1", "inspect", {})), 1)
        item = dict(TOOL_RESPONSE, type="function_call", status="completed")
        events = c.receive(ended(output=[item]))
        self.assertEqual([p["type"] for kind, p in events if kind == "send"], ["response.create"])
        self.assertEqual(len(events), 1)

    def test_malformed_calls_do_not_run(self):
        c = self.c
        c.receive(created())
        for payload in ("[0]", '{"a":1,"a":2}', "null", "undefined", '{"n":NaN}', "{}" * 5000, {}):
            self.assertEqual(c.receive(dict(TOOL_RESPONSE, arguments=payload))[0][0], "error")
        self.assertEqual(c.receive(dict(TOOL_RESPONSE, name="not_in_allowlist"))[0][0], "error")
        self.assertEqual(c.result("c1", "inspect", {}), [])
        self.assertIn(("interrupted", True), c.receive(ended(status="incomplete")))

    def test_only_completed_snapshot_can_propose(self):
        item = dict(TOOL_RESPONSE, type="function_call", status="completed")
        c = self.c
        c.receive(created())
        self.assertEqual(c.receive(ended(output=[item])), [("call", ("c1", "inspect", {}))])
        self.assertEqual(c.receive(ended(output=[item])), [])
        c = codec()
        configure(c)
        c.receive(created())
        self.assertEqual(c.receive(ended(status="cancelled", output=[item])), [("interrupted", True)])
