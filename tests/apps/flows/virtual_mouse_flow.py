"""离线验证真实 Qt 指针与专用资源管理器。模拟显示器只提供固定像素，绝不读取用户桌面。"""

from nowtime.adapters.windows import monitors
from tests.support.paths import PROJECT_ROOT
from tests.apps.fixtures.explorer import ExplorerFixture, _input_state, _measure
from tests.support.offline import offline
from tests.support.qt import until as wait_qt
from tests.desktop.fixtures.task_host import check_session_input
import os
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

import win32api
import win32con as wc
import win32gui as gui
import win32process
from PIL import Image
from PySide6.QtWidgets import QApplication

from nowtime.adapters.windows import background, foreground as desktop, watch
from nowtime.adapters.models import compatible as providers
from nowtime.application import session as realtime
from nowtime.application.actions import pointer as virtual_pointer
from nowtime.ui.controller import Companion
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE

BASE = PROJECT_ROOT / "build"
SAMPLE = "示例文件"
DATA = b"NowTime temporary file"


class FileFixture(ExplorerFixture):
    """只核对本次打开的独立文件列表，允许 Windows 复用未显示的预加载窗口。"""

    def close(self):
        """打开测试子目录后，关闭前核实窗口仍属于本任务且只含一个标签。"""
        from win32com.client import dynamic

        if self.root and gui.IsWindow(self.root) and not self._matches():
            windows = dynamic.Dispatch("Shell.Application").Windows()
            for index in range(windows.Count):
                window = windows.Item(index)
                if window and int(window.HWND) == self.root:
                    if Path(window.Document.Folder.Self.Path) == self.path / self.names[1]:
                        self.shell_title = gui.GetWindowText(self.root)
                    break
        super().close()


def until(test, timeout=12):
    """等待窗口与回执时同步检查用户输入，异常由外层停止会话并清理夹具。"""
    def ready():
        """应用每处理一轮事件就复查最初的输入时刻。"""
        check_session_input()
        return test()

    check_session_input()
    wait_qt(ready, timeout)


def send(panel, text):
    """从专用面板发出下一条指令前复查，不能把用户接管解释为可继续操作。"""
    panel.entry.setPlainText(text)
    check_session_input()
    panel.go.click()


def idle():
    """只在没有用户输入的时间段启动专用测试窗口。"""
    return (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF > 1600


def exercise(c, fixture):
    """用真实文件视图、真实操作调度和合成显示器复核拖放及失帧恢复。"""
    panel = c.panel
    src = fixture.path / SAMPLE
    target = fixture.path / fixture.names[1] / SAMPLE
    normal = fixture.path / "普通移动测试"
    moved = fixture.path / fixture.names[0] / normal.name
    src.write_bytes(DATA)
    normal.write_bytes(DATA)
    changed = Event()
    # 合成显示器只包含此视图，测量前将专用窗口放在可见区域，不获取输入焦点。
    fixture._check()
    width = min(1450, win32api.GetSystemMetrics(wc.SM_CXSCREEN) - 40)
    gui.SetWindowPos(fixture.root, wc.HWND_TOPMOST, 25, 50, width, 590, wc.SWP_NOACTIVATE)
    QApplication.processEvents()
    rect = desktop._rect(fixture.hwnd)
    box = (0, 0, rect[2] - rect[0], rect[3] - rect[1])
    layer = watch._Layer(fixture.hwnd, box, (fixture.pid, fixture.title), True)
    layers = [layer]
    original_screen = watch._screen
    session = desktop._session
    display = watch.Source(monitor=114, interactive=True)
    hit_test = gui.WindowFromPoint

    def hit(pos):
        """仅检查命中窗口与专用测试对象的关系，不读取窗口内容。"""
        handle = hit_test(pos)
        print("Hit view, Explorer, companion, cursor", desktop.within(fixture.hwnd, handle),
              desktop.within(fixture.root, handle),
              win32process.GetWindowThreadProcessId(handle)[1] == os.getpid(),
              virtual_pointer.is_overlay(handle))
        return handle

    @contextmanager
    def observed():
        """只记录测试边界处的错误类型和函数行号，避免输出文档及控件数据。"""
        with session() as api:
            try:
                yield api
            except Exception as exc:
                print(type(exc).__name__, [(f.name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)])
                raise

    def screen(*args):
        """模拟原显示器短时不可用，其他阶段使用真实采样实现。"""
        if changed.is_set():
            raise desktop.FrameMoved()
        return original_screen(*args)

    def view_ready():
        """仅在准备阶段等待列表刷新完成，每次重读前核验原测试窗口。"""
        fixture._check()
        try:
            nodes = fixture.snapshot().controls
        except desktop.DesktopError:
            return False
        return {SAMPLE, normal.name, *fixture.names} <= {n.name for n in nodes}

    def has_sample():
        """等待专用文件列表刷新。"""
        frame = c.session and c.session.feed.latest()
        if not c.session:
            raise AssertionError(panel.last.toPlainText())
        if frame and not getattr(has_sample, "reported", False):
            has_sample.reported = True
            print("Monitor frame", len(frame.snapshot.controls), "items, bound",
                  bool(frame.snapshot.regions[-1].client))
        return frame and any(n.name == SAMPLE for n in frame.snapshot.controls)

    def forbid(*args, **kwargs):
        """阻止测试意外访问真实输入、网络或全局激活接口。"""
        raise AssertionError("禁止全局输入、联网或激活")

    try:
        with (
            patch.object(monitors, "monitor", return_value=(rect, "合成测试屏幕")),
            patch.object(watch, "_layers", return_value=layers),
            patch.object(watch, "_monitor_pixels", side_effect=lambda _: Image.new("RGB", box[2:], "#e8eaff")),
            patch.object(watch, "_screen", side_effect=screen),
            patch.object(desktop, "_session", observed),
            patch.object(gui, "WindowFromPoint", side_effect=hit),
            patch.object(providers, "stream", side_effect=forbid),
            patch.object(desktop, "_send", side_effect=forbid),
            patch.object(gui, "SetForegroundWindow", side_effect=forbid),
            patch.object(win32api, "SetCursorPos", side_effect=forbid),
        ):
            until(view_ready, 8)
            print("Verified temporary file in Explorer")
            with desktop._session() as api:
                print("Protected", monitors.protected(api, fixture.hwnd), "rect match",
                      rect == desktop._rect(fixture.hwnd))
                controls = desktop._scan(api, fixture.hwnd, rect, True)
                print("Visible nodes", len(controls))
                row = next(n for n in controls if n.name == SAMPLE and n.role in (50007, 50029))
                if row.name_cell and row.hit_box[2] + 10 < row.box[2]:
                    # 与反馈相同，模拟面板只盖住右侧列，不盖住文件名。
                    edge = row.hit_box[2] - rect[0] + 6
                    layers.insert(0, watch._Layer(0, (edge, 0, box[2], box[3]), None))
                    print("File name visible, right columns covered")
                else:
                    print("View without separate name column", box[2], bool(row.name_cell))
            c.link.begin(realtime.Options(display, operate=True, autonomous=True))
            until(has_sample)
            s = c.session
            until(lambda: not c.session or s.latest_version >= 2 or s.stale, 14)
            if not c.session:
                raise AssertionError(panel.last.toPlainText())
            if s.stale:
                last = s.feed._latest
                print("Wait state", s.latest_version, last and last.version, s.feed._worker.is_alive())
                until(lambda: s.latest_version >= 2 and not s.stale)
            print("Two recent frames")
            pointer = int(panel.overlay.winId())
            baseline = _input_state()
            with _measure(fixture, baseline, pointer=pointer) as stats:
                # 先在专用资源管理器真实选中，合成显示器不会读取其他窗口。
                snap = fixture.snapshot()
                index = next(i for i, node in enumerate(snap.controls, 1) if node.name == SAMPLE)
                with ThreadPoolExecutor(max_workers=1) as worker:
                    check_session_input()
                    job = worker.submit(background.execute, snap, {"type": "click", "id": index})
                    until(job.done)
                    job.result()
                print("Explorer selection sent")
                until(lambda: (f := s.feed.latest()) and
                      any(n.selected and n.name == SAMPLE for n in f.snapshot.controls))
                changed.set()
                until(lambda: s.stale)
                assert c.session is s and not s.closed.is_set()
                assert "恢复" in panel.scope_text.text()
                print("Before first proposal, foreground changed", stats["foreground_changed"])
                fixture._check()
                gui.SetWindowPos(fixture.root, wc.HWND_TOPMOST, 0, 0, 0, 0,
                                 wc.SWP_NOMOVE | wc.SWP_NOSIZE | wc.SWP_NOACTIVATE)
                assert rect == desktop._rect(fixture.hwnd)
                send(panel, "演示拖到星期三的文件夹里")
                assert c.busy and src.exists()
                changed.clear()
                until(lambda: c.pending or not c.busy)
                assert c.pending and c.pending.demonstrate, panel.last.toPlainText()
                until(lambda: panel.overlay.isVisible() or not c.busy or not panel._waiting_frame)
                assert panel.overlay.isVisible(), panel.pointer_button.toolTip()
                print("Desktop pointer visible")
                hwnd = int(panel.overlay.winId())
                assert hwnd == pointer
                assert virtual_pointer.is_overlay(hwnd)
                pos = panel._cursor_position.physical
                print("Pointer in view", rect == desktop._rect(fixture.hwnd),
                      rect[0] <= pos[0] < rect[2] and rect[1] <= pos[1] < rect[3])
                assert desktop.within(fixture.hwnd, gui.WindowFromPoint(pos)), "专用窗口被遮挡"
                assert not panel.thumbnail.show_marker
                for selected in ("preview", "hidden", "desktop"):
                    option = next(a for a in panel.pointer_options.actions() if a.data() == selected)
                    check_session_input()
                    option.trigger()
                    assert panel.overlay.isVisible() == (selected == "desktop")
                    assert panel.thumbnail.show_marker == (selected == "preview")
                    assert Settings.load(c.prefs_path).pointer_mode == selected
                panel.grab().save(str(BASE / "virtual-mouse-preview.png"))
                print("After switching visibility, foreground changed", stats["foreground_changed"])
                until(lambda: not c.busy, 15)
                assert target.exists() and not src.exists(), panel.last.toPlainText()
                assert target.read_bytes() == DATA
                assert "已核对" in panel.last.toPlainText()
                assert not panel.overlay.isVisible() and not virtual_pointer.is_overlay(hwnd)
                assert s is c.session and not s.closed.is_set()
                print("After drag, foreground changed", stats["foreground_changed"])

                def updated(second=False):
                    """确认移动后观察器收到了真实文件列表的变化。"""
                    if c.session is not s:
                        raise AssertionError(panel.last.toPlainText())
                    frame = s.feed.latest()
                    if not frame:
                        return False
                    names = {node.name for node in frame.snapshot.controls if node.role in (50007, 50029)}
                    return ("星期三" in names and (normal.name in names) != second
                            and src.name not in names)

                until(updated, 15)
                send(panel, "把普通移动测试拖到星期一文件夹里")
                until(lambda: not c.busy)
                assert moved.exists() and not normal.exists(), panel.last.toPlainText()
                assert moved.read_bytes() == DATA
                print("PASS ordinary move from a named file")
                try:
                    until(lambda: updated(True))
                except AssertionError:
                    print("After move", s.stale, s.latest_version, s.feed._latest and s.feed._latest.version,
                          "real item count", len(fixture.snapshot().controls))
                    raise
                send(panel, "打开星期三")
                until(lambda: not c.busy)
                assert "已打开指定文件夹" in panel.last.toPlainText(), panel.last.toPlainText()
                print("PASS verified folder open")
                print("After open, foreground changed", stats["foreground_changed"])
                c.silence()
                until(lambda: s.feed.wait_closed(0.01))
            print("After session", stats)
            assert not stats["explorer_foreground"] and not stats["explorer_focus"]
            assert not stats["read_failed"]
            assert not stats["overlay_activated"]
            assert not stats["progress_activated"]
            check_session_input()
            assert not stats["visible_focus_changed"] or stats["input_changed"]
            assert not stats["pointer_changed"] or stats["input_changed"]
            print("PASS Explorer move, drop, recovery, pointer modes, input monitoring")
    finally:
        c.silence()
        for path in (target, src, normal, moved):
            if path.exists() and path.read_bytes() == DATA and path.resolve().is_relative_to(fixture.path.resolve()):
                path.unlink()


def main():
    """初始化专用应用和设置，退出时释放测试会话及临时窗口。"""
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    live2d.enableLog(False)
    live2d.init()
    until(idle, 35)
    try:
        check_session_input()
        with offline(), FileFixture() as fixture:
            check_session_input()
            left = max(0, app.primaryScreen().availableGeometry().right() - 295)
            c = Companion(Settings(pos=[left, 32], size=260, read_aloud=False), prefs_path=BASE / "qa-pointer.json")
            try:
                until(lambda: gui.GetForegroundWindow() not in (0, fixture.root), 5)
                exercise(c, fixture)
            finally:
                c.close()
                c.panel.hide()
                c.pet.hide()
                app.processEvents()
    finally:
        live2d.dispose()


if __name__ == "__main__":
    main()
