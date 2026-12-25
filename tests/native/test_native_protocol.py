"""Wire fixtures for https://aistudio.google.com/docs/live-api/live-interactions.

All media is in-memory test data. No WebSocket, real credentials or devices.
"""

import base64
import json
import random
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

from nowtime.adapters.models.live import protocol as live
from nowtime.adapters.models import compatible as providers

DUPLEX = next(e for e in live.ENGINES if e.model == "gemini-live-duplex-1")
MULTILINGUAL = next(e for e in live.ENGINES if e.model == "gemini-live-1")
QWEN = next(e for e in live.ENGINES if e.workspace)
TOOL = {
    "name": "inspect",
    "description": "核实最新画面",
    "parameters": {"type": "object", "properties": {}},
}
INSTRUCTION = "请用普通话回应。"


def jpeg(size=(120, 90), noisy=False):
    im = Image.new("RGB", size, "navy")
    if noisy:
        im.frombytes(random.Random(42).randbytes(size[0] * size[1] * 3))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=92)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            "GEMINI_API_KEY": "gemini-unit",
            "GOOGLE_API_KEY": "fallback-unit",
            "DASHSCOPE_API_KEY": "dashscope-unit",
            "DASHSCOPE_WORKSPACE_ID": "ws-unit",
            "DEEPSEEK_API_KEY": "text-unit",
        }
        mock = patch.object(live, "setting", side_effect=lambda name: self.values.get(name, ""))
        self.setting = mock.start()
        self.addCleanup(mock.stop)

    def test_google_key_only_to_pinned_host_and_never_url(self):
        url = "wss://generativelanguage.googleapis.com/v1beta/interactions/live"
        for profile in DUPLEX, MULTILINGUAL:
            self.assertEqual(profile.connection(), (url, {"x-goog-api-key": "gemini-unit"}))
        self.values.pop("GEMINI_API_KEY")
        self.assertEqual(DUPLEX.connection(), (url, {"x-goog-api-key": "fallback-unit"}))
        self.values.pop("GOOGLE_API_KEY")
        with self.assertRaisesRegex(live.LiveError, "GEMINI_API_KEY"):
            DUPLEX.connection()

    def test_dashscope_regions_cannot_receive_google_or_chat_keys(self):
        for profile in live.ENGINES:
            if not profile.region:
                continue
            uri, headers = profile.connection()
            endpoint = urlsplit(uri)
            host = (
                f"ws-unit.{profile.region}.maas.aliyuncs.com"
                if profile.workspace
                else {
                    "cn-beijing": "dashscope.aliyuncs.com",
                    "ap-southeast-1": "dashscope-intl.aliyuncs.com",
                }[profile.region]
            )
            self.assertEqual((endpoint.scheme, endpoint.netloc), ("wss", host))
            self.assertEqual(endpoint.query, "model=" + profile.model)
            self.assertEqual(headers, {"Authorization": "Bearer dashscope-unit"})
            self.assertNotIn("dashscope-unit", uri)
        del self.values["DASHSCOPE_API_KEY"]
        with self.assertRaisesRegex(live.LiveError, "DASHSCOPE_API_KEY"):
            QWEN.connection()

    def test_untrusted_profiles_rejected_before_secret_read(self):
        for profile in (
            replace(QWEN, region="cn-beijing.invalid"),
            replace(DUPLEX, model="another-model"),
            replace(QWEN, model=QWEN.model + "&next=evil.invalid"),
        ):
            with self.assertRaises(live.LiveError):
                profile.connection()
        self.setting.assert_not_called()

    def test_temporary_key_never_appears_in_profile_and_is_scoped_to_provider(self):
        access = live.Access(DUPLEX, "once-only", "")
        one = replace(DUPLEX, access=access)
        self.assertNotIn("once-only", repr(one))
        self.assertEqual(one.connection()[1]["x-goog-api-key"], "once-only")
        with self.assertRaises(live.LiveError):
            replace(QWEN, access=access).connection()
        access.clear()
        self.assertFalse(access.key)
        self.assertFalse(access.workspace)

    def test_workspace_must_be_one_dns_label(self):
        for value in (
            "",
            "test.",
            "domain.invalid/",
            "host:80",
            "a@host",
            "a\nb",
            "-a",
            "a-",
            "a" * 64,
        ):
            with self.subTest(workspace=value):
                self.values["DASHSCOPE_WORKSPACE_ID"] = value
                with self.assertRaisesRegex(live.LiveError, "DASHSCOPE_WORKSPACE_ID"):
                    QWEN.connection()

    def test_text_providers_cannot_be_configured_with_native_keys(self):
        for key in ("GOOGLE_API_KEY", "gemini_api_key", "DASHSCOPE_API_KEY"):
            for url in ("https://example.invalid/v1", "http://127.0.0.1:8000/v1"):
                with self.subTest(variable=key, url=url), self.assertRaises(providers.ProviderError):
                    providers.validate(providers.Provider("text", url, "custom", key))
        self.setting.assert_not_called()

    def test_invalid_secret_values_are_not_disclosed(self):
        for profile in DUPLEX, QWEN:
            for secret in ("token\r\nx-test: 1", "invalid token", "非ASCII", "x" * 4097):
                self.values[profile.key] = secret
                with self.assertRaises(live.LiveError) as err:
                    profile.connection()
                self.assertNotIn(secret, str(err.exception))


class WindowsSettingTests(unittest.TestCase):
    def test_setting_prefers_process_then_user_then_machine_without_real_lookup(self):
        name = "NOWTIME_OFFLINE_UNIT"
        with (
            patch.object(live.os, "environ", {name: "  process  "}),
            patch.object(live.winreg, "OpenKey") as registry,
            patch.object(
                live.winreg, "QueryValueEx", side_effect=[OSError(), (" machine ", 1)]
            ) as read,
        ):
            self.assertEqual(live.setting(name), "process")
            registry.assert_not_called()
            del live.os.environ[name]
            self.assertEqual(live.setting(name), "machine")
            self.assertEqual(
                [call.args[0] for call in registry.call_args_list],
                [live.winreg.HKEY_CURRENT_USER, live.winreg.HKEY_LOCAL_MACHINE],
            )
            self.assertTrue(all(call.args[1] == name for call in read.call_args_list))


class GeminiWireTests(unittest.TestCase):
    def setUp(self):
        self.c = DUPLEX.protocol(INSTRUCTION, [TOOL])

    def receive(self, event_type, **data):
        return self.c.receive({"event_type": event_type, **data})

    def test_raw_websocket_create_without_persistence(self):
        self.assertTrue(DUPLEX.duplex)
        self.assertFalse(MULTILINGUAL.duplex)
        for profile in DUPLEX, MULTILINGUAL:
            codec = profile.protocol(INSTRUCTION, [TOOL])
            [setup] = json.loads(json.dumps(codec.setup()))
            self.assertEqual(setup["event_type"], "interaction.create")
            self.assertIs(setup["store"], False)
            self.assertEqual(setup["model"], profile.model)
            self.assertEqual(setup["system_instruction"], INSTRUCTION)
            self.assertEqual(setup["tools"], [dict(TOOL, type="function")])
            config = setup["generation_config"]
            self.assertEqual(config["thinking_level"], "low")
            self.assertEqual(config["speech_config"][0]["voice"], "Fola")
            self.assertEqual(config["audio_config"]["input_stream"], "audio/pcm;rate=16000")
            self.assertNotIn("previous_interaction_id", setup)
            self.assertNotIn("tools", profile.protocol(INSTRUCTION, []).setup()[0])
        self.assertNotIn("type", TOOL)

    def test_single_stream_text_support(self):
        with self.assertRaises(live.LiveError):
            self.c.text("停止")
        self.assertEqual(
            MULTILINGUAL.protocol("", []).text("换一项"),
            [{"event_type": "input", "content": [{"type": "text", "text": "换一项"}]}],
        )
        # interaction.cancel would terminate the whole peer, not just barge in.
        self.assertEqual(self.c.interrupt(), [])

    def test_drain_reconnect_reuses_interaction_and_resumes_without_audio_start(self):
        self.assertEqual(
            self.receive("interaction.created", interaction_id="active-1"), [("ready", True)]
        )
        self.receive("output.transcript.start", transcript_id="before", source="user")
        self.assertEqual(self.receive("interaction.requires_reconnection"), [("drain", True)])
        self.assertEqual(self.c.resume(), [{"event_type": "interaction.connect", "id": "active-1"}])
        self.assertEqual(self.receive("interaction.connected"), [("ready", True)])
        self.assertEqual(self.c.interaction_id, "active-1")
        self.assertEqual(self.receive("output.audio.append", data="AAA="), [("audio", b"\x00\x00")])
        self.assertEqual(
            self.receive(
                "output.transcript.delta", source="model", transcript_id="before", text="继续"
            ),
            [("caption", "继续")],
        )

    def test_silence_stays_pcm_and_output_is_24khz(self):
        for ms in (20, 40, 100, 200, 500):
            pcm = bytes(16 * 2 * ms)
            [message] = self.c.audio(pcm)
            self.assertEqual(message["event_type"], "input.audio.append")
            self.assertEqual(base64.b64decode(message["data"], validate=True), pcm)
        self.assertEqual(self.receive("output.audio.start", mime_type="audio/pcm;rate=24000"), [])
        zeros = bytes(24 * 2 * 20)
        self.assertEqual(
            self.receive("output.audio.append", data=base64.b64encode(zeros).decode("ascii")),
            [("audio", zeros)],
        )
        self.assertEqual(self.receive("output.audio.stop"), [])
        self.assertEqual(self.receive("interaction.status_update", status="idle"), [("turn_end", True)])

    def test_corrupt_output_audio_never_reaches_playback(self):
        for mime in ("audio/pcm;rate=16000", "audio/pcm;rate=240000", "audio/mpeg"):
            with self.assertRaises(live.LiveError):
                self.receive("output.audio.start", mime_type=mime)
        for data in ("!not-base64!", "AA=="):
            with self.assertRaises(ValueError):
                self.receive("output.audio.append", data=data)

    def test_continuous_jpeg_payload(self):
        data = jpeg()
        self.assertEqual(live.video_image(data), data)
        self.assertEqual(
            self.c.video(data),
            [{"event_type": "input.video.append", "mime_type": "image/jpeg", "data": data}],
        )

    def test_non_jpeg_visual_payload_is_rejected(self):
        image = BytesIO()
        Image.new("RGB", (8, 8), "navy").save(image, "PNG")
        with self.assertRaises((OSError, ValueError)):
            live.video_image(base64.b64encode(image.getvalue()).decode("ascii"))
        with self.assertRaises(ValueError):
            live.video_image("invalid-base64!")

    def test_video_size_limits_both_axes_and_wire_budget(self):
        for size in [(1920, 1080), (900, 1600), (960, 960), (1280, 720)]:
            with self.subTest(size=size):
                frame = live.video_image(jpeg(size, noisy=size == (1280, 720)))
                decoded = base64.b64decode(frame, validate=True)
                self.assertLessEqual(len(decoded), 185 * 1024)
                self.assertLess(len(frame), 256 * 1024)
                with Image.open(BytesIO(decoded)) as im:
                    self.assertEqual(im.format, "JPEG")
                    self.assertLessEqual(max(im.size), 1280)
                    self.assertLessEqual(min(im.size), 720)
                    self.assertAlmostEqual(im.width / im.height, size[0] / size[1], delta=0.01)

    def test_interleaved_model_and_user_transcripts(self):
        for tid, owner in (("x", "model"), ("y", "user")):
            self.assertEqual(
                self.receive("output.transcript.start", transcript_id=tid, source=owner), []
            )
        for tid, channel, mode, text in (
            ("x", "caption_preview", "interim", "一"),
            ("y", "heard_preview", "interim", "先"),
            ("x", "caption", "final", "一共"),
            ("y", "heard", "final", "先停一下"),
            ("x", "caption", "final", "两项"),
        ):
            event = self.receive(
                "output.transcript.delta", transcript_id=tid, transcription_type=mode, text=text
            )
            self.assertEqual(event, [(channel, text)])
        self.assertEqual(
            self.receive("output.transcript.stop", transcript_id="y"), [("heard_end", True)]
        )
        self.assertEqual(
            self.receive("output.transcript.stop", transcript_id="x"), [("caption_end", True)]
        )

    def test_async_call_identity_and_tool_failures(self):
        for args in ({"request": 1}, '{"request":1}'):
            self.assertEqual(
                self.receive("function_call", name="inspect", arguments=args, call_id="id-42"),
                [("call", ("id-42", "inspect", {"request": 1}))],
            )
        for result, failed in (({"ok": True}, False), ({"error": "expired"}, True)):
            self.assertEqual(
                self.c.result("id-42", "inspect", result),
                [
                    {
                        "event_type": "function_result",
                        "name": "inspect",
                        "call_id": "id-42",
                        "result": result,
                        "is_error": failed,
                    }
                ],
            )

    def test_error_payload_never_echoes_server_text(self):
        for code in (400, "401", 403, 429, "RESOURCE_EXHAUSTED", "unknown"):
            [(kind, message)] = self.receive(
                "error", error={"code": code, "message": "private-fixture"}
            )
            self.assertEqual(kind, "error")
            self.assertNotIn("private-fixture", message)

    def test_status_transitions_and_non_executable_echoes(self):
        self.assertEqual(self.receive("output.interrupted"), [("interrupted", True)])
        for status in ("in_progress", "requires_action"):
            self.assertEqual(self.receive("interaction.status_update", status=status), [])
        for status in ("completed", "cancelled", "failed"):
            self.assertEqual(
                self.receive("interaction.status_update", status=status), [("ended", True)]
            )
        for kind in ("interaction.completed", "interaction.cancelled"):
            self.assertEqual(self.receive(kind), [("ended", True)])
        for kind in ("step.start", "step.delta", "step.stop", "usage_update", "unrelated"):
            self.assertEqual(self.receive(kind, name="inspect", arguments={}, call_id="id-42"), [])
