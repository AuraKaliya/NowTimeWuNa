"""离屏核对视觉探索授权以及工作线程迟到的指针和定位结果。"""

import os
import subprocess
import sys
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nowtime.application import coordination
from nowtime.core.actions import Position
from tests.support.paths import PROJECT_ROOT


def check_picker():
    """只在独立离屏进程创建 Qt 组件，窗口和显示器全部来自合成列表。"""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QCheckBox, QWidget

    from nowtime.core.profiles import Provider
    from nowtime.ui import dialogs
    from tests.session.flows.panel_preview import sources

    app = QApplication([])
    assert app.platformName() == "offscreen"
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    panel = QWidget()
    panel.mic = QCheckBox(panel)
    errors = []

    def capture(exc_type, error, traceback):
        """让 Qt 槽函数中的异常也能使离屏子进程失败，并保留原始堆栈。"""
        errors.append(error)
        sys.__excepthook__(exc_type, error, traceback)

    sys.excepthook = capture

    def picker(vision=True):
        """模拟用户进入实时协作，选中唯一主窗口并开启自主操作。"""
        provider = Provider("测试", "https://example.invalid", "sample", "", vision)
        dialog = dialogs.LivePicker(panel, SimpleNamespace(provider=provider, profiles=[provider], active=0))
        dialog.show()
        assert not dialog.ok.isEnabled()
        dialog.source.setCurrentIndex(1)
        assert dialog.mode.currentIndex() == 0 and not dialog.visual_explore.isVisible()
        dialog.mode.setCurrentIndex(3)
        return dialog

    def grant(dialog):
        """记忆需要额外授权，取消后不能随模式恢复自动开启。"""
        assert dialog.images.isChecked() and dialog.progressive.isChecked()
        assert dialog.visual_explore.isVisible() and not dialog.visual_explore.isChecked()
        assert not dialog.visual_memory.isVisible() and not dialog.visual_memory.isChecked()
        dialog.visual_explore.click()
        assert dialog.visual_memory.isVisible() and not dialog.visual_memory.isChecked()
        assert not any(g.isChecked() for g in dialog.gesture_choices.values())
        dialog.gesture_choices["click"].click()
        dialog.visual_memory.click()
        assert dialog.visual_memory.isChecked()

    def revoked(dialog):
        """授权收回时同时验证可见状态与勾选值。"""
        assert not any(g.isChecked() for g in dialog.gesture_choices.values())
        for item in (dialog.visual_explore, dialog.visual_memory):
            assert not item.isVisible() and not item.isChecked()

    with (sources([(1, "绘图窗口"), (2, "画布副本")]),
          patch.object(dialogs.desktop, "is_browser", return_value=False)):
        d = picker()
        grant(d)
        d.visual_explore.click()
        grant(d)
        d.ok.click()
        opts = d.result_options
        assert opts.visual_explore and opts.visual_memory and opts.progressive and opts.autonomous
        assert opts.visual_gestures == ("click",)
        assert opts.operate and opts.source.hwnd == 1 and opts.source.vision and not opts.canvas

        d = picker()
        for switch in (d.images, d.follow, d.progressive):
            grant(d)
            switch.click()
            revoked(d)
            switch.click()
        grant(d)
        d.peers[0].setCurrentIndex(1)
        revoked(d)
        d.peers[0].setCurrentIndex(0)
        for mode in (0, 1, 2):
            grant(d)
            d.mode.setCurrentIndex(mode)
            revoked(d)
            d.mode.setCurrentIndex(3)
        grant(d)
        d.source.setCurrentIndex(2)
        revoked(d)
        assert d.mode.currentIndex() == 0
        d.mode.setCurrentIndex(3)
        grant(d)
        d.source.setCurrentIndex(3)
        d.mode.setCurrentIndex(3)
        revoked(d)
        d.ok.click()
        opts = d.result_options
        assert opts.source.monitor == 21 and not opts.visual_explore and not opts.visual_memory

        d = picker()
        grant(d)
        d.populate()
        revoked(d)
        assert not d.ok.isEnabled() and not d.source.currentData()
        d.reject()

        d = picker(False)
        revoked(d)
        assert not d.images.isEnabled() and not d.images.isChecked()
        d.ok.click()
        assert not d.result_options.visual_explore and not d.result_options.visual_memory

    with (sources([(1, "写作"), (2, "绘图")]), patch.object(dialogs.desktop, "is_browser", return_value=False)):
        # 无屏幕时明确开启语音。撤销开麦或更换模型都必须清除暂定转写的外发授权。
        first = Provider("服务甲", "https://example.invalid", "one", "", True)
        second = Provider("服务乙", "https://example.invalid", "two", "", False)
        # 不打开设备、不联网，在开始协作前反馈服务配置问题。换到仅本机应能继续。
        missing = Provider("未配置", "https://example.invalid", "one", "NOWTIME_TEST_MISSING")
        d = dialogs.LivePicker(panel, SimpleNamespace(profiles=[missing], active=0))
        d.show()
        d.voice.click()
        with patch.dict("os.environ", {}, clear=True):
            d.ok.click()
        assert d.result_options is None and "未找到密钥" in d.info.text()
        d.models.setCurrentIndex(d.models.count() - 1)
        assert not d.info.text() and not d.voice.isChecked()
        d.voice.click()
        d.ok.click()
        assert d.result_options.local_only and d.result_options.mic

        cfg = SimpleNamespace(provider=first, profiles=[first, second], active=0)
        d = dialogs.LivePicker(panel, cfg)
        d.show()
        assert d.models.isVisible() and not d.once.isVisible() and not d.transmit.isVisible()
        for level in range(4):
            choice = dialogs.LivePicker(panel, cfg)
            choice.show()
            choice.source.setCurrentIndex(1)
            choice.mode.setCurrentIndex(level)
            choice.voice.setChecked(True)
            choice.once.click()
            assert not choice.early.isVisible() and not choice.alerts.isVisible()
            assert not choice.progressive.isVisible() and not choice.follow.isVisible()
            choice.ok.click()
            grant = choice.result_options
            assert grant.once and grant.mic and grant.provider == first and not grant.duplex
            assert grant.foreground_control == bool(level)
            assert grant.operate == bool(level) and grant.auto == (level == 2)
            assert grant.autonomous == (level == 3) and not grant.source.vision
        # 选择接收方不能顺带开麦、确认连续音画或保留旧的操作许可。
        from nowtime.adapters.models.live import protocol
        with patch.object(protocol, "setting", return_value=""):
            choice = dialogs.LivePicker(panel, cfg)
            choice.show()
            choice.models.setCurrentIndex(choice.models.findText(protocol.ENGINES[0].name))
            choice.source.setCurrentIndex(1)
            choice.mode.setCurrentIndex(3)
            choice.secret.setText("temporary-fixture")
            assert not choice.ok.isEnabled() and not choice.voice.isChecked()
            choice.accept()
            assert choice.result_options is None
            choice.transmit.click()
            choice.models.setCurrentIndex(choice.models.findText(protocol.ENGINES[2].name))
            assert not choice.secret.text() and not choice.transmit.isChecked()
            assert not choice.source.currentData() and not choice.mode.currentIndex()
            choice.source.setCurrentIndex(1)
            choice.transmit.click()
            choice.ok.click()
            assert choice.result_options is None
            choice.secret.setText("temporary-fixture")
            choice.ok.click()
            grant = choice.result_options
            assert grant.native == protocol.ENGINES[2] and grant.mic and grant.source.vision
            assert not grant.once and not grant.operate and not grant.provider and not grant.local_only
            grant.native.access.clear()
        assert not d.ok.isEnabled() and not d.voice.isChecked()
        d.voice.click()
        d.advanced.toggle.click()
        d.early.click()
        assert d.early.isChecked()
        d.ok.click()
        options = d.result_options
        assert options.source is None and options.provider == first and options.early and options.mic
        assert not options.operate and options.duplex

        d = dialogs.LivePicker(panel, cfg)
        d.show()
        d.source.setCurrentIndex(1)
        d.mode.setCurrentIndex(3)
        d.peers[0].setCurrentIndex(1)
        d.voice.click()
        d.models.setCurrentIndex(1)
        assert not d.source.currentData() and not d.peers[0].currentData()
        assert not d.ok.isEnabled() and not d.mode.currentIndex() and not d.voice.isChecked()
        d.source.setCurrentIndex(1)
        assert not d.images.isChecked() and not d.early.isChecked()
        d.ok.click()
        options = d.result_options
        assert options.provider == second and not options.mic and not options.duplex
        assert not options.operate and not options.source.vision and cfg.active == 0 and cfg.provider == first

        d = dialogs.LivePicker(panel, cfg)
        d.models.setCurrentIndex(d.models.count() - 1)
        d.source.setCurrentIndex(1)
        d.mode.setCurrentIndex(3)
        d.ok.click()
        options = d.result_options
        assert options.local_only and options.provider is None and options.duplex
        assert not options.mic and not options.alerts and not options.progressive and not options.early
    # 浏览器共用前台控制入口，原有宿主专用手势继续关闭。
    with (sources([(1, "浏览器"), (4, "绘图")]),
          patch.object(dialogs.desktop, "is_browser", side_effect=lambda s: s.hwnd == 1)):
        d = picker()
        revoked(d)
        assert d.ok.isEnabled() and "允许控制" in d.ok.text()
        assert "前台" in d.rule.text() and "虚拟键鼠" in d.rule.text()
        d.mode.access.button(0).click()
        assert not d.mode.confirm.isVisible() and d.mode.currentIndex() == 0
        d.mode.access.button(1).click()
        assert d.mode.confirm.isVisible() and d.mode.currentIndex() == 1
        d.mode.policy.button(1).click()
        assert d.mode.currentIndex() == 2 and d.ok.isEnabled()
        d.mode.policy.button(2).click()
        d.ok.click()
        assert d.result_options.autonomous and d.result_options.foreground_control
        assert not d.result_options.progressive and d.progressive.isHidden()
        d = picker()
        d.source.setCurrentIndex(2)
        assert not d.mode.currentIndex() and not d.mode.confirm.isVisible()
        d.mode.setCurrentIndex(3)
        d.peers[0].setCurrentIndex(1)
        assert d.ok.isEnabled() and d.selected_source(False).peers[0].hwnd == 1
        assert d.progressive.isHidden() and not d.planning()
        d.mode.setCurrentIndex(1)
        assert d.ok.isEnabled()
        d.ok.click()
        assert d.result_options.foreground_control and not d.result_options.autonomous
        assert not d.result_options.source.peers
    app.processEvents()
    if errors:
        raise errors[0]


class VisualPickerTests(unittest.TestCase):
    """不启动用户应用、网络服务或可见窗口。"""

    def test_offscreen_grants(self):
        """独立运行，避免与其它测试使用的 Qt 事件循环共用进程。"""
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-X", "utf8", "-m", "tests.session.test_visual_picker"],
            cwd=PROJECT_ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            capture_output=True, encoding="utf8", errors="replace", timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS offscreen", result.stdout)


class VisualMessageTests(unittest.TestCase):
    """以实际消息调度和取消逻辑验证代次，定时回调由测试显式触发。"""

    def setUp(self):
        """用轻量宿主替代前台窗口，保留完整接收和取消过程。"""
        self.timer = self.enterContext(patch.object(coordination, "schedule"))
        self.session = SimpleNamespace(options=SimpleNamespace(visual_explore=True), complete=Mock())
        self.host = host = SimpleNamespace(
            session=self.session, generation=10, closing=False, stop=Event(), panel=Mock(),
            native=SimpleNamespace(call=None), cfg=SimpleNamespace(),
            steps=[], refresh=Mock(), voice=Mock(), deep=None, reply=None, pet=Mock(), working=False,
        )
        host.commands = host
        host.cancel = lambda: coordination.cancel(host)
        host.on_message = lambda *args: coordination.on_message(host, *args)
        self.point = Position((30, 70), (.25, .75))
        from tests.vision.test_scene_understanding import sample
        self.frame = sample()
        self.session.feed = Mock()
        self.session.feed.latest.return_value = self.frame
        self.result = ("找到入口", self.point.preview, self.frame)

    def test_stale_marker(self):
        """预览收到结果时已经没有新帧，不应在旧位置标记。"""
        self.session.feed.latest.return_value = None
        self.host.on_message(10, "visual_result", self.result)
        self.host.panel.virtual_cursor.assert_called_once_with(None, "")
        self.timer.assert_not_called()

    def test_read_marker_on_readonly_panel(self):
        """只读气泡接收定位结果，预览标注不升级为后台或桌面鼠标。"""
        self.session.options.operate = self.session.options.visual_explore = False
        self.session.source = SimpleNamespace(vision=True)
        self.host.text = ""
        self.host.reply = bubble = Mock()
        self.host.activity = ""
        self.host.on_message(10, "read_marker", self.result)
        bubble.setText.assert_called_once_with("找到入口")
        self.host.panel.virtual_cursor.assert_called_once_with(self.point.preview, "候选位置")
        self.host.panel.show_pointer.assert_not_called()
        self.session.complete.assert_called_once_with("找到入口", [])

    def test_revoked_or_late_messages(self):
        """新一轮、失去权限、解除共享或停止后，旧消息不能重新显示指针或答复。"""
        for state in ("old", "denied", "closed", "stopped"):
            with self.subTest(state=state):
                self.host.session = None if state == "closed" else self.session
                self.session.options.visual_explore = state != "denied"
                if state == "stopped":
                    self.host.stop.set()
                token = 9 if state == "old" else 10
                self.host.on_message(token, "visual_pointer", self.point)
                self.host.on_message(token, "visual_result", self.result)
                self.assertEqual(self.host.panel.mock_calls, [])
                self.session.complete.assert_not_called()
                self.timer.assert_not_called()

    def test_cancel_and_release(self):
        """按消息顺序检查显示、正常释放和中途打断。"""
        host = self.host
        host.on_message(10, "visual_pointer", self.point)
        host.panel.show_pointer.assert_called_once_with(self.point)
        host.on_message(10, "visual_pointer", None)
        host.panel.virtual_cursor.assert_called_with(None, "")
        host.on_message(10, "visual_pointer", self.point)
        host.cancel()
        host.panel.virtual_cursor.assert_called_with(None, "")
        host.panel.reset_mock()
        host.stop = Event()
        host.on_message(10, "visual_pointer", self.point)
        self.assertEqual(host.panel.mock_calls, [])

    def test_result_expires_only_in_its_session_and_generation(self):
        """正常答复显示预览位置，不动桌面，旧定时器不能擦除下一轮标记。"""
        host = self.host
        host.on_message(10, "visual_result", self.result)
        self.session.complete.assert_called_once_with(self.result[0], [])
        host.panel.add.assert_called_once_with(self.result[0])
        host.panel.show_pointer.assert_not_called()
        self.assertEqual(host.panel.virtual_cursor.call_args.args[0], self.point.preview)
        expire = self.timer.call_args.args[1]
        host.panel.reset_mock()
        host.session = None
        expire()
        host.session = self.session
        host.generation += 1
        expire()
        host.panel.virtual_cursor.assert_not_called()
        host.generation -= 1
        expire()
        host.panel.virtual_cursor.assert_called_once_with(None, "")


if __name__ == "__main__":
    check_picker()
    print("PASS offscreen")
