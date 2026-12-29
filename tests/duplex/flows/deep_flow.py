"""在专用窗口中核对本机预定位、文字预览、改口与定稿后的操作。"""

from tests.support.offline import offline
from tests.support.qt import title, until
import os
import subprocess
import sys
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import win32api
import win32con
import win32gui as gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.application.modes import duplex as deep_link
from nowtime.adapters.models import tool_calls as deep_model
from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.ui.controller import Companion
from nowtime.ui.dialogs import LivePicker
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE


class SilentAudio:
    def __init__(self, emit, *, observer=None):
        self.emit = emit
        self.closed = False

    def start(self):
        self.emit("listening", True)

    def close(self):
        self.closed = True

    def wait_closed(self, timeout):
        return self.closed


def answer(req, *parts):
    for text in parts:
        req.post("chunk", text)
    req.post("finish", "".join(parts))


def exercise(c, hwnd, pid, checked):
    w = c.panel
    requests = []

    def run(frame, history, question, dialogue, steps, operate, stop, post, *, channel=None):
        requests.append(
            SimpleNamespace(
                frame=frame,
                history=history,
                question=question,
                dialogue=dialogue,
                steps=steps,
                operate=operate,
                stop=stop,
                post=post,
            )
        )

    def take(words):
        until(lambda: bool(requests), 5)
        req = requests.pop(0)
        assert req.question == words and not req.stop.is_set()
        if c.session.feed:
            assert req.operate and req.frame.image
            assert (req.frame.snapshot.hwnd, req.frame.snapshot.pid) == (hwnd, pid)
        else:
            assert not req.operate and req.frame is None and not req.history
        return req

    def preview(room, words):
        room.hear("onset", None)
        room.hear("partial", words)
        until(lambda: room.draft.partial == words and c.near)
        assert not room.preview
        room.hear("quiet", None)
        return take(words)

    with patch.object(deep_model, "run", run):
        def select_text(local):
            dlg = c.modal
            assert isinstance(dlg, LivePicker)
            assert not hasattr(dlg, "spoken_reply") and not dlg.early.isChecked()
            if local:
                dlg.models.setCurrentIndex(dlg.models.count() - 1)
                dlg.voice.setChecked(True)
                dlg.source.setCurrentIndex(1)
                dlg.mode.setCurrentIndex(1)
                assert not dlg.early.isVisible() and not dlg.alerts.isVisible()
                assert dlg.grab().save("build/text-picker.png")
            else:
                dlg.voice.setChecked(True)
                dlg.early.setChecked(True)
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture-only"}):
                dlg.ok.click()
            assert not dlg.isVisible()

        QTimer.singleShot(90, lambda: select_text(False))
        w.live.click()
        text = c.deep
        until(lambda: c.listening)
        assert not hasattr(text, "speaker") and not hasattr(w, "sound")
        candidate = preview(text, "给我解释一下")
        answer(candidate, "第一句", "。")
        until(lambda: w.draft.isVisible())
        assert "第一句" in w.draft.text() and not text.s.dialogue
        text.hear("partial", "给我解释一下天气")
        until(lambda: not w.draft.isVisible())
        assert candidate.stop.is_set()
        text.hear("final", "给我解释一下天气")
        current = take("给我解释一下天气")
        answer(current, "已改口。")
        until(lambda: not c.busy)
        assert w.last.toPlainText() == "已改口。" and "第一句" not in repr(text.s.dialogue)
        candidate = preview(text, "另一个问题")
        answer(candidate, "正式文字。")
        until(lambda: w.draft.isVisible())
        text.hear("final", "另一个问题")
        until(lambda: text.reused == 1 and not c.busy)
        assert not w.draft.text() and not requests and w.last.toPlainText() == "正式文字。"
        c.submit("后台分析第一段")
        first = take("第一段")
        assert not first.operate and not c.busy
        c.submit("前台问题")
        front = take("前台问题")
        answer(front, "前台回复")
        until(lambda: not c.busy)
        assert not first.stop.is_set() and w.last.toPlainText() == "前台回复"
        c.submit("后台分析第二段")
        second = take("第二段")
        assert first.stop.is_set()
        answer(first, "旧结果")
        answer(second, "新结果")
        until(lambda: text.analysis.active is None)
        assert w.last.toPlainText().endswith("新结果") and not c.pending
        assert "新结果" not in repr(text.s.dialogue)
        c.submit("后台分析第三段")
        third = take("第三段")
        c.submit("取消后台分析")
        assert third.stop.is_set()
        c.submit("后台分析第四段")
        fourth = take("第四段")
        w.end_live.click()
        assert fourth.stop.is_set()
        print("PASS independent read-only delegation, replacement, cancel and scope close")
        print("PASS input-only text preview, revision, reuse and no playback")

        QTimer.singleShot(90, lambda: select_text(True))
        w.live.click()
        local = c.deep
        until(lambda: local.s.latest_version >= 2 and c.listening)
        assert local.channel is None and not checked(107)
        local.hear("onset", None)
        local.hear("partial", "勾选显示行号")
        until(lambda: w.thumbnail.point is not None)
        assert not c.pending and not requests and not checked(107)
        local.hear("final", "勾选显示行号")
        until(lambda: c.pending is not None)
        local.hear("final", "取消后台分析")
        until(lambda: not c.pending and not c.busy)
        assert not checked(107)
        c.submit("勾选显示行号")
        until(lambda: c.pending is not None)
        local.hear("onset", None)
        w.approve.click()
        until(lambda: not c.pending and c.near)
        assert not checked(107)
        local.hear("final", "标出显示行号")
        until(lambda: w.thumbnail.point is not None and not c.busy)
        assert not c.pending and not requests
        assert "显示行号" in w.progress.text()
        assert w.grab().save("build/text-target.png")
        c.submit("勾选显示行号")
        until(lambda: c.pending is not None)
        w.approve.click()
        until(lambda: not c.busy)
        assert checked(107) and "已核对" in w.last.toPlainText(), w.last.toPlainText()
        c.submit("勾选显示行号")
        until(lambda: not c.busy)
        assert checked(107) and not c.pending and "当前已勾选" in w.last.toPlainText()
        assert not requests
        w.end_live.click()
        assert not local.s.dialogue and not w.draft.text() and not w.thumbnail.point
        print("PASS offline final-only UIA plan, blocked stale approval, readback and no retry")


@offline()
def test():
    app = QApplication([])
    from nowtime.ui.panel import _has_detail

    sample = QPixmap(320, 72)
    sample.fill(QColor("#ffffff"))
    assert not _has_detail(sample)
    painter = QPainter(sample)
    painter.drawText(35, 45, "显示行号")
    painter.end()
    assert _has_detail(sample)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    proc = subprocess.Popen(
        [sys.executable, "tests/desktop/fixtures/practice.py", "--window"], stdout=subprocess.PIPE, text=True
    )
    hwnd, pid = map(int, proc.stdout.readline().split())

    def ours():
        return (
            gui.IsWindow(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.GetClassName(hwnd) == "NowTimeUiTest"
            and gui.GetWindowText(hwnd) == title
        )

    def fixture_guard(s, *args):
        assert ours() and (s.hwnd, s.pid) == (hwnd, pid)

    def fixture_hit(api, point, expected, *, exact=False):
        # Keep UIA in the child process even if another application covers the fixture.
        assert exact and expected.role == 50002 and ours()
        ident = {"自动换行": 106, "显示行号": 107}[expected.name]
        child = gui.GetDlgItem(hwnd, ident)
        assert gui.GetParent(child) == hwnd and win32process.GetWindowThreadProcessId(child)[1] == pid
        view = SimpleNamespace(ElementFromPoint=lambda _: api.ElementFromHandle(child))
        return actual_hit(view, point, expected, exact=True)

    actual_hit = desktop._check_hit

    observe = desktop._observe

    def fixture_observe(api, target, *args, **kwargs):
        assert ours() and target == hwnd
        return observe(api, target, *args, **kwargs)

    def checked(ident):
        assert ours() and ident in (106, 107)
        child = gui.GetDlgItem(hwnd, ident)
        assert gui.GetParent(child) == hwnd and win32process.GetWindowThreadProcessId(child)[1] == pid
        return gui.SendMessage(child, win32con.BM_GETCHECK, 0, 0)

    try:
        assert ours()
        with ExitStack() as stack:
            traps = [
                stack.enter_context(patch(path, side_effect=AssertionError(path)))
                for path in (
                    "socket.socket.connect",
                    "nowtime.adapters.models.compatible.stream",
                    "sounddevice.RawInputStream",
                    "sounddevice.RawOutputStream",
                    "nowtime.adapters.audio.voice._load_model",
                    "win32api.SetCursorPos",
                    "nowtime.adapters.windows.foreground._send",
                    "nowtime.adapters.windows.watch._monitor_pixels",
                    "win32gui.SetForegroundWindow",
                )
            ]
            stack.enter_context(patch.object(Settings, "save"))
            stack.enter_context(patch.object(deep_link, "DeepAudio", SilentAudio))
            stack.enter_context(patch.object(deep_model, "FlashSession", create=True))
            stack.enter_context(patch.object(win32api, "GetAsyncKeyState", return_value=0))
            stack.enter_context(patch.object(desktop, "list_windows", lambda: [(hwnd, title)]))
            stack.enter_context(patch.object(watch, "list_monitors", return_value=[]))
            stack.enter_context(patch.object(gui, "GetForegroundWindow", return_value=hwnd))
            stack.enter_context(patch.object(desktop, "_observe", fixture_observe))
            stack.enter_context(patch.object(desktop, "_guard", side_effect=fixture_guard))
            stack.enter_context(patch.object(desktop, "_check_hit", fixture_hit))
            c = Companion(Settings(pos=[1090, 340]))
            errors = []

            def failed(t, exc, tb):
                sys.__excepthook__(t, exc, tb)
                errors.append(exc)
                if c.modal:
                    c.modal.reject()

            with patch.object(sys, "excepthook", failed):
                try:
                    QTest.qWait(360)
                    exercise(c, hwnd, pid, checked)
                finally:
                    c.silence()
                    QTimer.singleShot(60, c.quit)
                    app.exec()
                    c.close()
            assert not errors
            for trap in traps:
                trap.assert_not_called()
            print(
                "PASS no network, physical audio, system input, monitor capture or SetForegroundWindow"
            )
    finally:
        if ours():
            gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        proc.wait(timeout=4)
        proc.stdout.close()


if __name__ == "__main__":
    test()
