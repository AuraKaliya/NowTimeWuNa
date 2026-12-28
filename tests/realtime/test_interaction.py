"""Text-only routing regressions. No desktop, network, subprocess or live credentials."""

from tests.support.frames import frame
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


from nowtime.application.conversation import delegation, interaction
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.adapters.vision import local_vision
from nowtime.adapters.models import compatible as providers
from nowtime.application import session as realtime
from nowtime.adapters.windows import watch
from nowtime.application.modes.standard import LiveLink


class LocalTests(TestCase):
    def setUp(self):
        self.source = watch.Source(22, "示例", 1)
        self.frame = frame(10, "按钮", image="YWJj")
        self.reader = self.enterContext(patch.object(gpu_ocr, "Worker")).return_value
        self.reader.failed = False
        self.line = gpu_ocr.Line("自动换行", (20, 60, 80, 140), 0.98)
        self.reader.latest.return_value = (self.line,)
        self.session = realtime.Session(
            realtime.Options(
                self.source,
                deep=True,
                mic=True,
                operate=True,
                ocr=True,
                provider=providers.PRESETS[0],
            ),
            Mock(),
            factory=Mock(),
        )
        self.local = interaction.Interaction(self.session)

    def test_ocr_is_for_locating_only(self):
        for final in (False, True):
            result = self.local.resolve("自动换行在哪里", self.frame, final=final)
            self.assertEqual(result.position, (0.05, 0.1))
            self.assertIsNone(result.plan)
            self.assertIsNone(self.local.resolve("勾选自动换行", self.frame, final=final))
        self.reader.latest.return_value = (self.line, self.line)
        self.assertIsNone(self.local.resolve("标出自动换行", self.frame, final=True).position)
        self.reader.latest.return_value = (replace(self.line, score=0.71),)
        self.assertIsNone(self.local.resolve("标出自动换行", self.frame, final=True))

    def test_no_tool_on_location_miss_readback_and_deny(self):
        for phrase in (
            "只标出没有的按钮",
            "只讲解如何勾选自动换行",
            "只告诉我展开目录的步骤",
            "如何使用这个菜单",
            "先别点",
            "显示行号是否勾选",
            "不要勾选显示行号",
            "等等，只标出来",
        ):
            self.assertFalse(self.local.may_operate(phrase), phrase)
        for phrase in ("本机 识字。", "识别窗口文字？", "提取画面文字！"):
            self.assertTrue(self.local.handles(phrase))
            self.assertFalse(self.local.may_operate(phrase))
            self.assertEqual(self.local.resolve(phrase, self.frame, final=True).text, self.line.text)
        self.assertTrue(self.local.may_operate("点击测试按钮"))

    def test_marker_removed_by_scope_and_frame_change(self):
        panel = Mock()
        hit = self.local.resolve("标出自动换行", self.frame, final=False)
        self.local.indicate(panel, self.frame, hit, preview=True)
        self.local.observe(panel, replace(self.frame, version=11), monotonic())
        self.assertIsNotNone(self.local.mark)
        self.local.observe(panel, replace(self.frame, version=12, image="YWJk"), monotonic())
        panel.virtual_cursor.assert_called_with(None, "")
        self.session.close()
        self.local.close()
        self.reader.close.assert_called_once()
        self.assertIsNone(self.local.resolve("本机识字", self.frame, final=True))
        other = replace(self.frame, snapshot=replace(self.frame.snapshot, pid=4))
        self.assertFalse(interaction.same_view(self.frame, other))

    def test_text_only_share_forbids_ocr(self):
        with self.assertRaises(ValueError):
            replace(self.session.options, source=replace(self.source, vision=False))
        local = replace(self.session.options, provider=providers.LOCAL_VISION)
        with self.assertRaises(ValueError):
            replace(local, alerts=True)
        self.session.options = local
        self.assertFalse(self.local.may_operate("点击确认"))

    def test_notice_bound_to_selected_provider(self):
        profile = providers.Provider("fixture", "http://127.0.0.1:9999/v1", "demo", "", True)
        s = self.session
        s.options = replace(s.options, provider=profile, operate=False, alerts=True)
        s.sample = Mock(return_value=self.frame)
        s.notice = Mock(return_value=(Event(), self.frame, ()))
        c = Mock(
            closing=False,
            busy=False,
            near=False,
            modal=False,
            pending=None,
            not_before=0,
        )
        c.panel.entry.toPlainText.return_value = ""
        c.deep = Mock(preview=None, draft=SimpleNamespace(prefix=""), analysis=None)
        c.launch.side_effect = lambda f: f()
        link = SimpleNamespace(current=s, owner=c, listening_preview=None)
        with patch("nowtime.application.modes.standard.turns.live") as send:
            LiveLink.tick(link)
        self.assertIs(send.call_args.args[0], profile)

    def test_delegation_commands_only(self):
        self.assertEqual(delegation.parse("后台 分析：新工作"), ("start", "新工作"))
        self.assertEqual(delegation.parse("取消后台分析。"), ("cancel", ""))
        self.assertIsNone(delegation.parse("不要后台分析"))


class ManagedTests(TestCase):
    def test_background_replacement_coalesces_and_expires(self):
        from PySide6.QtCore import QObject

        r = QObject()
        r.c = Mock()
        r.closed = Event()
        r.vision = None
        r.channel = object()
        r.s = Mock(source=None, dialogue=[])
        r.s.closed = Event()
        r.c.deep = r
        r.c.closing = False
        with patch("nowtime.application.conversation.delegation.QTimer"), patch("nowtime.adapters.models.tool_calls.run") as send:
            analysis = delegation.Analysis(r)
            for i in range(10):
                self.assertTrue(analysis.handle(f"后台分析 {i}"))
            r.c.launch.assert_called_once()
            r.c.launch.call_args.args[0]()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[2], "9")
            self.assertFalse(send.call_args.args[5])
            token = analysis.active
            analysis.expire()
            self.assertTrue(token.is_set())
            r.c.panel.add.reset_mock()
            analysis.deliver(token, "finish", "obsolete")
            r.c.panel.add.assert_not_called()

    def test_occupied_port_never_contacts_other_service(self):
        service = local_vision.Managed()
        with (
            patch.object(local_vision, "available", return_value=True),
            patch.object(local_vision, "command", side_effect=RuntimeError),
            patch.object(local_vision.subprocess, "Popen") as process,
            patch.object(local_vision.httpx, "Client") as network,
        ):
            with self.assertRaises(providers.ProviderError):
                service.ensure(Event())
            service.close()
            self.assertTrue(service.wait_closed())
            process.assert_not_called()
            network.assert_not_called()

    def test_cancelled_before_start_and_before_body(self):
        service = local_vision.Managed()
        stop = Event()
        stop.set()
        with patch.object(service, "start") as start:
            with self.assertRaises(providers.ProviderError):
                service.ensure(stop)
            start.assert_not_called()
            service._pid = 123
            service._ready.set()
            with patch.object(local_vision, "_owns_listener", return_value=False):
                with self.assertRaises(providers.ProviderError):
                    service.ensure(Event())
        service.close()
        self.assertTrue(service.wait_closed())
