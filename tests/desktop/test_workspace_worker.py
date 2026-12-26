"""工作桌面入口与授权的离线验证。只使用模拟会话、合成窗口和离屏 Qt。"""

import ctypes
import os
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import replace
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.paths import PATHS, ROOT, active_paths, work_paths


class WorkspaceAgentTests(TestCase):
    def test_entry(self):
        """命令文件不转发外部参数，配置绑定调用进程的会话。"""
        command = (ROOT / "工作桌面.cmd").read_text("ascii")
        self.assertIn('cd /d "%~dp0"', command)
        self.assertIn(r'"build\venv\Scripts\pythonw.exe" -B -X utf8 -m nowtime --workspace-agent', command)
        self.assertNotIn("%*", command)

        def session(pid, address):
            """模拟进程所在会话与控制台会话不同。"""
            self.assertEqual(pid, os.getpid())
            ctypes.cast(address, ctypes.POINTER(ctypes.c_uint32))[0] = 8
            return 1

        with patch("ctypes.WinDLL") as dll:
            kernel = dll.return_value
            kernel.ProcessIdToSessionId.side_effect = session
            kernel.WTSGetActiveConsoleSessionId.return_value = 1
            expected = work_paths(PATHS, "8", 8, 1)
            self.assertEqual(active_paths(PATHS, ["--workspace-agent"]), expected)
            self.assertEqual(active_paths(PATHS, ["--work-session", "8"]), expected)
            for args in (["--work-session", "2"], ["--workspace-agent", "8"], ["--workspace-agent=8"],
                         ["--work-session", "--workspace-agent"], ["--workspace-agent", "--work-session", "8"]):
                with self.assertRaises(ValueError):
                    active_paths(PATHS, args)
            kernel.WTSGetActiveConsoleSessionId.return_value = 8
            with self.assertRaises(ValueError):
                active_paths(PATHS, ["--workspace-agent"])
            kernel.ProcessIdToSessionId.side_effect = None
            kernel.ProcessIdToSessionId.return_value = 0
            with self.assertRaises(ValueError):
                active_paths(PATHS, ["--workspace-agent"])

    def test_only_agent(self):
        """重复启动不唤醒任何面板。持锁期间只装配子端，退出异常也要解锁。"""
        from nowtime import bootstrap, ui

        agent = Mock()
        agent.run.return_value = 5
        with (patch.object(sys, "argv", ["nowtime", "--workspace-agent"]),
              patch.object(bootstrap, "create_application") as create,
              patch.object(bootstrap, "QLockFile") as lock,
              patch.object(bootstrap, "QLocalSocket") as socket,
              patch.object(ui, "workspace_worker", agent, create=True)):
            instance = lock.return_value
            instance.tryLock.return_value = False
            self.assertEqual(bootstrap.run(), 0)
            socket.assert_not_called()
            agent.run.assert_not_called()
            instance.unlock.assert_not_called()
            instance.tryLock.return_value = True
            self.assertEqual(bootstrap.run(), 5)
            agent.run.assert_called_once_with(create.return_value)
            instance.unlock.assert_called_once()
            agent.run.side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                bootstrap.run()
            self.assertEqual(instance.unlock.call_count, 2)

    def test_offscreen(self):
        """在单独的离屏进程验证窗口选择、配对、撤销与关闭。"""
        with TemporaryDirectory(dir=ROOT / "build") as folder:
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "tests.desktop.test_workspace_worker", "--offscreen"],
                cwd=ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", TEMP=folder, TMP=folder),
                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS offscreen", result.stdout)


class _Link:
    """保留真实 Worker 状态机，只替换跨会话传输。"""

    def __init__(self):
        self.requests, self.results = Queue(), Queue()
        self.send = self.results.put
        self.closed = Event()
        self.close = self.closed.set

    def receive(self, timeout):
        """模拟一次有限时长的协议等待。"""
        try:
            return self.requests.get(timeout=timeout)
        except Empty:
            return None

    def check(self):
        """关闭后不能继续使用旧连接。"""
        assert not self.closed.is_set()


def _offscreen():
    """不枚举或激活真实窗口，不打开管道，不访问服务。"""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QLineEdit
    from nowtime.adapters.windows import workspace_task
    from nowtime.application.ports import observation
    from nowtime.core.observation import DesktopError
    from nowtime.core.profiles import Provider
    from nowtime.ui import dialogs, workspace_worker as ui
    from nowtime.ui.style import STYLE

    app = QApplication([])
    assert app.platformName() == "offscreen"
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)

    def wait(done):
        """只等待当前测试任务，不依赖真实桌面空闲状态。"""
        deadline = monotonic()+4
        while not done():
            app.processEvents()
            sleep(.01)
            assert monotonic() < deadline
        app.processEvents()

    provider = Provider("离线样本", "https://example.invalid", "模型甲", "TEST_SECRET", True)
    cfg = ui.Settings(profiles=[replace(provider, name="文字服务", vision=False), provider])
    titles = {10: "作品", 11: "子窗口", 12: "弹窗", 13: "协作浏览器", 14: "作品"}
    born = (123, "sample")
    with ExitStack() as stack:
        def given(target, name, **kwargs):
            """所有系统调用固定在本组虚拟数据上。"""
            return stack.enter_context(patch.object(target, name, **kwargs))

        given(ui, "PATHS", new=replace(PATHS, work_session=8))
        given(ui, "workspace_target", return_value=True)
        credentials = given(ui, "check_credentials")
        available = given(ui.window_capture, "available", return_value=True)
        valid = given(ui.workspace_pipe, "assert_child")
        connect = given(ui.workspace_pipe, "connect")
        build = given(workspace_task, "Executor")
        given(ui.Settings, "load", return_value=cfg)
        sources = given(observation, "list_sources", return_value=list(titles.items()))
        given(dialogs.win32process, "GetWindowThreadProcessId", side_effect=lambda h: (0, 100+h))
        given(ui.win32gui, "GetWindowRect", return_value=(3, 2, 180, 70))
        owner = given(ui.win32gui, "GetWindow", side_effect=lambda h, _: 10 if h == 12 else 0)
        given(ui.foreground, "foreground_root", side_effect=lambda h: 10 if h == 11 else h)
        given(dialogs.web_session, "find", side_effect=lambda h: h == 13)
        given(ui.window_tree, "identify", side_effect=lambda h: (100+h, titles[h]))
        given(ui.win32ts, "ProcessIdToSessionId", return_value=8)
        process = given(ui.window_tree, "process", return_value=born)
        valid.side_effect = DesktopError("工作桌面不可用")
        panel = ui.AgentWindow()
        stack.callback(panel.shutdown)
        panel.show()
        app.processEvents()
        assert "不可用" in panel.status.text()
        sources.assert_not_called()
        valid.side_effect = None
        panel.refresh.click()
        assert panel.windowModality() == Qt.NonModal
        assert panel.testAttribute(Qt.WA_ShowWithoutActivating)
        assert not panel.windowFlags() & Qt.WindowStaysOnTopHint
        assert panel.source.count() == 3 and panel.source.currentData() is None
        assert "TEST_SECRET" not in panel.provider.currentText() and "https" not in panel.provider.currentText()
        assert panel.code.echoMode() == QLineEdit.Password
        assert not panel.pair.isEnabled() and not panel.visual.isChecked()
        panel.source.setCurrentIndex(1)
        assert not panel.visual.isEnabled() and "后台" in panel.status.text()
        panel.provider.setCurrentIndex(1)
        assert panel.visual.isEnabled() and cfg.provider is provider
        panel.visual.click()
        assert "切到前台" in panel.status.text()
        panel.gestures["drag"].click()
        panel.provider.setCurrentIndex(0)
        assert not panel.visual.isChecked() and not panel.gestures["drag"].isChecked()
        panel.provider.setCurrentIndex(1)
        panel.visual.click()
        panel.gestures["click"].click()
        panel.source.setCurrentIndex(2)
        assert not panel.visual.isChecked() and not any(item.isChecked() for item in panel.gestures.values())
        panel.code.setText("ABCD-9876-5678")
        process.return_value = (456, "sample")
        panel.pair.click()
        assert "变化" in panel.status.text()
        process.return_value = born
        owner.side_effect = lambda *_: 10
        panel.pair.click()
        connect.assert_not_called()
        owner.side_effect = None
        owner.return_value = 0

        # 输入配对码也不能绕过工作端自身的凭据和组件检查。
        credentials.side_effect = ui.ProviderError("缺少配置")
        panel.pair.click()
        assert "缺少配置" in panel.status.text()
        credentials.side_effect = None
        panel.visual.click()
        available.return_value = False
        panel.pair.click()
        assert "单窗采集" in panel.status.text()
        connect.assert_not_called()
        available.return_value = True
        panel.visual.click()

        # 连接阶段目标被另一个进程替换，尚未派发授权。
        link = connect.return_value = _Link()
        process.side_effect = [born, (789, "sample")]
        panel.pair.click()
        wait(lambda: panel._connection is None)
        assert "变化" in panel.status.text() and link.closed.is_set() and link.results.empty()
        build.assert_not_called()
        process.side_effect = None

        def pair(visual):
            """仅通过面板控件发起一次配对，保留真实协议和线程。"""
            link = connect.return_value = _Link()
            panel.source.setCurrentIndex(2)
            if visual:
                panel.visual.click()
                panel.gestures["click"].click()
                panel.gestures["scroll"].click()
            panel.code.setText("ABCD-9876-5678")
            panel.pair.click()
            assert panel.code.text() == "" and not panel.form.isEnabled()
            assert ("切到前台" if visual else "后台") in panel.status.text()
            wait(lambda: not link.results.empty())
            scope = link.results.get_nowait()
            expected = ("click", "scroll") if visual else ()
            assert scope == {"op": "scope", "title": "作品  ·  2", "provider": "离线样本  ·  模型甲",
                             "mode": "visual" if visual else "controls", "gestures": list(expected)}
            options, identity, settings = build.call_args.args
            assert identity == born and settings is cfg
            assert options.operate and options.progressive and options.autonomous and not options.mic
            assert options.visual_gestures == expected and options.visual_explore == options.source.vision == visual
            assert options.source.hwnd == 14 and not options.source.follow and not options.source.peers
            return link

        link = pair(False)
        build.return_value.run.assert_not_called()
        link.requests.put({"op": "release"})
        wait(lambda: panel._connection is None)
        assert link.closed.is_set() and link.results.get_nowait() == {"op": "released"}
        assert "交还" in panel.status.text() and panel.source.currentData() is None

        # 点停止并关闭，执行线程尚未退出时保持互斥，且不假报已交还。
        started, cancelled, release = Event(), Event(), Event()

        def blocked(words, permit):
            """模拟模型或执行器退出时需要回收资源。"""
            started.set()
            while not permit.is_set():
                sleep(.01)
            cancelled.set()
            release.wait(3)
            return "stopped", "已撤销", 0

        build.return_value.run.side_effect = blocked
        link = pair(True)
        for packet in ({"op": "ping", "n": 1}, {"op": "arm"}, {"op": "run", "id": 1, "text": "测试"}):
            link.requests.put(packet)
        wait(lambda: link.results.qsize() == 3)
        assert [link.results.get_nowait()["op"] for _ in range(3)] == ["alive", "armed", "accepted"]
        assert not started.is_set()
        link.requests.put({"op": "start", "id": 1})
        wait(started.is_set)
        panel.stop_button.click()
        panel.close()
        wait(cancelled.is_set)
        assert panel.isVisible() and not panel.pair.isEnabled() and not link.closed.is_set()
        release.set()
        wait(lambda: not panel.isVisible())
        assert link.closed.is_set() and panel._connection is None and build.return_value.close.call_count == 2

        # Qt 被系统直接退出时，仍须撤销握手并等待线程回收。
        pairing, stopped = Event(), Event()

        def pending(code, stop):
            """连接尚未建立时可以撤销，不能转入任务服务。"""
            pairing.set()
            if stop.wait(3):
                stopped.set()
            raise DesktopError("未建立连接")

        connect.side_effect = pending
        pending_panel = ui.AgentWindow()
        stack.callback(pending_panel.shutdown)
        pending_panel.source.setCurrentIndex(1)
        pending_panel.code.setText("ABCD-9876-5678")
        pending_panel.pair.click()
        wait(pairing.is_set)
        with patch.object(ui, "AgentWindow", return_value=pending_panel):
            QTimer.singleShot(0, lambda: app.exit(7))
            assert ui.run(app) == 7
        assert stopped.is_set() and pending_panel._connection is None and build.call_count == 2
        assert "nowtime.ui.controller" not in sys.modules and "nowtime.ui.pet" not in sys.modules
    print("PASS offscreen")


if __name__ == "__main__" and sys.argv[1:] == ["--offscreen"]:
    _offscreen()
