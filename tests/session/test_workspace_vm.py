"""离屏贯通两侧工作入口和协议。内存端点替代虚拟机，执行器不发出真实动作。"""
import os
import subprocess
import sys
from threading import Lock
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.paths import ROOT


class GuestPanelTests(TestCase):
    def test_pair_and_revoke(self):
        """独立 Qt 进程只允许离屏运行。"""
        tmp = str(ROOT / "build" / "tmp")
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "tests.session.test_workspace_vm"],
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen", TEMP=tmp, TMP=tmp),
                                timeout=18, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)


def _offline():
    """核实两侧 UI 发起的配对、授权、执行、接管、交还与断线。"""
    from PySide6.QtWidgets import QApplication
    from nowtime.ui import workspace as ui, workspace_worker as agent
    from nowtime.application.workspace import Scope
    from nowtime.adapters.windows import workspace_vm as vm, workspace_task
    from tests.desktop.test_workspace_stream import Endpoint

    app = QApplication([])
    assert app.platformName() == "offscreen"
    desk = ui.Workspace()
    target = vm.target_id("df4ad390-dad8-4643-b86c-1c4406446acb")
    paths = SimpleNamespace(guest=True, work_session=3)
    scope = Scope("未见的画布", "来宾模型", "visual", ("drag",))

    def wait(predicate):
        """仅处理离屏事件，后台线程在两侧真实推进。"""
        end = monotonic() + 3
        while not predicate():
            app.processEvents()
            assert monotonic() < end, (desk.state, desk.result.toPlainText())
            sleep(.005)

    desk.environment.setCurrentIndex(1)
    desk.vmid.setText("127.0.0.1")
    desk.vm_pair.click()
    assert not desk.peer and "VMId" in desk.result.toPlainText()
    desk.vmid.setText(str(target))
    for failure in ("", "lost", "abort"):
        lock = Lock()
        a, b = (Endpoint(lock, 29, 4096) for _ in range(2))
        a.other, b.other = b, a
        executor = Mock()
        executor.ready.return_value = True
        executor.run.return_value = ("takeover", "用户接管", 1)
        with patch.object(vm, "host_ready"), patch.object(vm, "guest_console", return_value=target), \
                patch.object(vm, "_accept", return_value=a) as accept, patch.object(vm, "_connect", return_value=b), \
                patch.object(agent, "_owner", return_value=7), patch.object(agent, "PATHS", paths), \
                patch.object(vm, "PATHS", paths), patch.object(workspace_task, "Executor", return_value=executor), \
                patch.object(ui.host, "run_viewer") as viewer, patch.object(ui.pipe, "accept") as local:
            desk.vm_pair.click()
            peer = desk.peer
            assert len(desk.code) == 32 and not desk.vmid.isEnabled() and not desk.viewer
            shown = desk.hint.text().splitlines()[0].split("  ", 1)[1]
            assert len(shown.split()) == 8
            work = agent._Connection(shown.lower(), SimpleNamespace(source=1), 7, None, scope)
            work.start()
            try:
                wait(lambda: desk.state == "bound")
                assert not desk.code and not desk.send.isEnabled() and desk.setup.isHidden()
                accept.assert_called_once_with(target, peer.stop)
                desk.environment.setCurrentIndex(0)
                desk._launch()
                desk._pair()
                assert desk.virtual and desk.environment.currentIndex() == 1
                desk.arm.click()
                wait(lambda: desk.state == "idle")
                vm.assert_guest(3)
                if failure:
                    if failure == "lost":
                        b.close()
                    else:
                        desk.words.setPlainText("启动前取消")
                        desk.send.click()
                        desk.halt.click()
                        desk.disconnect.click()
                        assert not desk.vm_reset.isHidden() and desk.disconnect.isHidden()
                    wait(lambda: desk.failed)
                    assert not desk.environment.isEnabled() and not desk.send.isEnabled()
                    desk.vm_reset.click()
                    assert not desk.failed and not desk.peer and not desk.state
                    desk._receive(peer, {"op":"armed"})
                    assert not desk.send.isEnabled()
                    executor.run.assert_not_called()
                else:
                    desk.words.setPlainText("调整左上角的图形  ")
                    desk.send.click()
                    wait(lambda: desk.state == "review")
                    assert "已暂停" in desk.result.toPlainText() and not desk.send.isEnabled()
                    assert executor.run.call_count == 1 and executor.run.call_args.args[0] == "调整左上角的图形  "
                    desk.release.click()
                    wait(lambda: not desk.peer)
                    assert not desk.failed and "已交还" in desk.result.toPlainText()
                viewer.assert_not_called()
                local.assert_not_called()
            finally:
                peer.stop.set()
                work.stop.set()
                work.join(2)
                peer.thread.join(2)
                assert not work.is_alive() and not peer.thread.is_alive() and vm._live is None
    desk.environment.setCurrentIndex(0)
    assert not desk.virtual and not desk.failed and not desk.send.isEnabled()
    desk.shutdown()


if __name__ == "__main__":
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("仅限离屏测试。")
    _offline()
