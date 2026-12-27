"""Wire fixtures for https://aistudio.google.com/docs/live-api/live-interactions.

All media is in-memory test data. No WebSocket, real credentials or devices.
"""

import base64
import random
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

from nowtime.adapters.models.live import protocol as live
from nowtime.adapters.models import compatible as providers

OTHER = next(e for e in live.ENGINES if not e.workspace)
QWEN = next(e for e in live.ENGINES if e.workspace)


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

    def test_every_profile_requests_text_only_and_refuses_retired_models(self):
        for engine in live.ENGINES:
            code = engine.protocol("", [])
            config = code.receive({"type": "session.created"})[0][1]["session"]
            self.assertEqual(config["modalities"], ["text"])
            self.assertNotIn("output", config["audio"])
            self.assertNotIn("voice", config)
        for model in ("gemini-live-duplex-1", "gemini-live-1"):
            with self.assertRaises(live.LiveError):
                live.Engine("原有连接", model).protocol("", [])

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
            replace(OTHER, model="another-model"),
            replace(QWEN, model=QWEN.model + "&next=evil.invalid"),
        ):
            with self.assertRaises(live.LiveError):
                profile.connection()
        self.setting.assert_not_called()

    def test_temporary_key_never_appears_in_profile_and_is_scoped_to_provider(self):
        access = live.Access(OTHER, "once-only", "")
        one = replace(OTHER, access=access)
        self.assertNotIn("once-only", repr(one))
        self.assertEqual(one.connection()[1]["Authorization"], "Bearer once-only")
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
        for profile in OTHER, QWEN:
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


class ImageTests(unittest.TestCase):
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
