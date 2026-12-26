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
        """模拟用户进入普通实时协作，选中唯一主窗口并开启自主操作。"""
        provider = Provider("测试", "https://example.invalid", "sample", "", vision)
        dialog = dialogs.LivePicker(panel, SimpleNamespace(provider=provider, read_aloud=False))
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
          patch.object(dialogs.browser_controls, "is_browser", return_value=False)):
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

    # sources 将 4 号窗口模拟为协作浏览器。用 1 号模拟个人浏览器，专用路由两者都不放行。
    with (sources([(1, "普通浏览器"), (4, "协作浏览器")]),
          patch.object(dialogs.browser_controls, "is_browser", side_effect=lambda s: s.hwnd == 1)):
        d = picker()
        assert d.source.currentData()[0] == 1 and d.images.isChecked()
        revoked(d)
        d.source.setCurrentIndex(2)
        assert d.source.currentData()[0] == 4
        d.mode.setCurrentIndex(3)
        d.images.setChecked(True)
        revoked(d)
        d.ok.click()
        assert not d.result_options.visual_explore and not d.result_options.visual_memory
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
            native=SimpleNamespace(call=None), cfg=SimpleNamespace(read_aloud=False),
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
