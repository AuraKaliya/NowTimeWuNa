"""隔离 Qt 进程内检验本机工作桌面的入口、配对、隐藏、交还和故障。"""

import os
from queue import SimpleQueue
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nowtime.paths import ROOT


class WorkDeskTests(TestCase):

    def test_offscreen(self):
        """不在真实 Qt 平台下加载面板，管道、查看器和输入全部替换。"""
        tmp = str(ROOT / "build" / "tmp")
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "tests.session.test_work_desk", "--offline"],
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen", TEMP=tmp, TMP=tmp),
                                capture_output=True, timeout=15, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OFFLINE OK", result.stdout)

    def test_independent_stop(self):
        """关闭普通会话不得自动撤销工作桌面，全局停止则两侧一起撤销。"""
        from unittest.mock import Mock
        from nowtime.ui.controller import Companion

        owner = Mock()
        Companion.silence(owner)
        owner.workdesk.stop_task.assert_not_called()
        Companion.stop_all(owner)
        owner.workdesk.stop_task.assert_called_once()
        owner.silence.assert_called_once()


def _offline():
    """只允许内存回执进入。逐步模拟跨线程事件交错，不创建真实窗口。"""
    from PySide6.QtWidgets import QApplication
    from nowtime.ui import workspace as ui
    from nowtime.application.workspace import Scope
    from nowtime.ui.style import STYLE

    app = QApplication([])
    assert app.platformName() == "offscreen"
    app.setStyleSheet(STYLE)

    def channel(*args):
        """不启动连接，模拟仍存活的两个工作线程。"""
        return SimpleNamespace(stop=Event(), commands=SimpleQueue(), alive=lambda: True)

    with patch.object(ui, "Channel", side_effect=channel):
        desk = ui.Workspace()
        assert desk.viewer is None
        receive = desk._receive
        desk.launch.click()
        first = desk.viewer
        receive(first, "disconnected 516")
        assert desk.viewer is None and not desk.failed and not desk.send.isEnabled()
        assert "516" in desk.result.toPlainText() and "未建立" in desk.result.toPlainText()
        desk.launch.click()
        receive(desk.viewer, "disconnected 516 extra")
        assert "516" not in desk.result.toPlainText() and desk.viewer is None
        desk.launch.click()
        viewer = desk.viewer
        receive(first, "disconnected 516")
        assert viewer is desk.viewer and not desk.result.toPlainText()
        receive(viewer, "ready 3")
        assert desk.mode == "hidden" and not desk.send.isEnabled()
        desk.setup.click()
        assert viewer.commands.get_nowait() == "setup"
        receive(viewer, "setup")
        desk.pair.click()
        stale = desk.peer
        desk.cancel.click()
        assert stale.stop.is_set()
        desk.pair.click()
        peer = desk.peer
        scope = Scope("<b>样本</b>", "测试模型", "visual", ("drag",)).packet()
        receive(stale, scope)
        assert desk.state == "pairing"
        receive(peer, scope)
        assert desk.state == "bound" and not desk.send.isEnabled() and not desk.code
        desk.arm.click()
        assert viewer.commands.get_nowait() == "watch" and peer.commands.empty()
        receive(viewer, "hidden")
        assert peer.commands.empty()
        receive(viewer, "visible")
        assert peer.commands.get_nowait() == {"op":"arm"}
        receive(peer, {"op":"armed"})
        desk.words.setPlainText("动态目标 " * 1000)
        assert not desk.send.isEnabled()
        desk.words.setPlainText("🌲 保留原话  ")
        desk.send.click()
        assert peer.commands.get_nowait() == {"op":"run","id":1,"text":"🌲 保留原话  "}
        desk._view("setup")
        assert viewer.commands.empty()
        desk.halt.click()
        assert peer.commands.get_nowait() == {"op":"stop","id":1}
        receive(peer, {"op":"accepted","id":1})
        assert desk.state == "stopping" and peer.commands.empty()
        receive(peer, {"op":"done","id":1,"result":"stopped","steps":0,"message":"已取消"})
        assert desk.state == "idle"
        desk.words.setPlainText("第二条")
        desk.send.click()
        assert peer.commands.get_nowait()["id"] == 2
        receive(peer, {"op":"accepted","id":2})
        assert peer.commands.get_nowait() == {"op":"start","id":2}
        desk.hide_view.click()
        assert viewer.commands.get_nowait() == "hide"
        receive(viewer, "hidden")
        desk.close()
        assert desk.state == "running" and not peer.stop.is_set()
        receive(peer, {"op":"done","id":2,"result":"uncertain","steps":1,"message":"请复核"})
        assert desk.state == "review" and not desk.send.isEnabled()
        desk.release.click()
        desk._view("setup")
        assert viewer.commands.empty() and peer.commands.get_nowait() == {"op":"release"}
        receive(peer, {"op":"released"})
        assert not desk.state
        desk.setup.click()
        assert viewer.commands.get_nowait() == "setup"
        receive(viewer, "setup")
        desk.pair.click()
        receive(desk.peer, scope)
        desk.arm.click()
        receive(viewer, "visible")
        receive(desk.peer, {"op":"armed"})
        active = desk.peer
        assert active.commands.get_nowait() == {"op":"arm"}
        desk.words.setPlainText("新任务")
        desk.send.click()
        assert active.commands.get_nowait()["id"] == 1
        receive(peer, {"op":"done","id":1,"result":"complete","steps":1,"message":"迟到回执"})
        assert desk.state == "sending" and "迟到回执" not in desk.result.toPlainText()
        receive(active, {"op":"accepted","id":1})
        assert active.commands.get_nowait() == {"op":"start","id":1}
        receive(active, {"op":"done","id":1,"result":"takeover","steps":0,"message":"目标已变化"})
        assert desk.state == "review" and "等待交还" in desk.status.text()
        assert "已暂停" in desk.result.toPlainText()
        desk.words.setPlainText("接管后不能发出")
        desk.send.click()
        desk._view("setup")
        assert active.commands.empty() and not desk.send.isEnabled()
        desk.release.click()
        assert active.commands.get_nowait() == {"op":"release"}
        receive(active, {"op":"released"})
        assert not desk.state
        desk.setup.click()
        receive(viewer, "setup")
        desk.pair.click()
        receive(desk.peer, scope)
        desk.arm.click()
        receive(viewer, "visible")
        receive(desk.peer, {"op":"armed"})
        receive(desk.peer, None)
        assert desk.failed
        desk._view("setup")
        receive(viewer, None)
        assert desk.failed and desk.launch.isHidden()
        desk.resume.click()
        assert desk.recovering and not desk.state
        receive(desk.viewer, "disconnected 260")
        assert desk.failed and desk.launch.isHidden() and "260" in desk.result.toPlainText()
        desk.resume.click()
        receive(desk.viewer, "ready 3")
        assert not desk.failed and desk.mode == "hidden" and not desk.state
        desk.setup.click()
        receive(desk.viewer, "busy")
        assert not desk.pending and desk.mode == "hidden" and not desk.send.isEnabled()
        desk.shutdown()
    print("OFFLINE OK")


if __name__ == "__main__" and sys.argv[1:] == ["--offline"]:
    _offline()
