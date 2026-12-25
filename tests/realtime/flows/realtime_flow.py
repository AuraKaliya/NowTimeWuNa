"""Integrated offline real-time session; only the disposable Win32 fixture is observed."""

from tests.support.offline import offline
from tests.support.qt import until
import ctypes
import json
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import win32api
import win32con
import win32gui as gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.adapters.models import compatible as providers
from nowtime.ui.controller import Companion
from nowtime.ui.dialogs import LivePicker
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE

out = Path("build")
title = "NowTime · 操作验证"


def test():
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    c = Companion(Settings(pos=[1090, 340], read_aloud=True), prefs_path=out / "qa-live.json")
    w = c.panel
    errors = []

    def failed(t, exc, tb):
        sys.__excepthook__(t, exc, tb)
        errors.append(exc)
        if c.modal:
            c.modal.reject()

    sys.excepthook = failed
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

    calls = []

    def answer(provider, messages, stop):
        parts = messages[1]["content"]
        text = parts[0]["text"] if isinstance(parts, list) else parts
        ctx = json.loads(text.splitlines()[0])
        calls.append(ctx)
        if "观察条件" in ctx:
            yield '{"notice":"测试出现新提示。"}'
            return
        q = ctx["最新用户话语（优先）"]
        if "只读" in q:
            yield "这是"
            yield "只读回答。"
        elif "慢" in q:
            stop.wait(4)
            yield '{"type":"done","text":"迟到的答复"}'
        elif "自动换行" in q:
            nodes = json.loads(text.splitlines()[-1])["控件"]
            boxes = {n["名称"]: n for n in nodes if "已勾选" in n}
            states = [boxes.get(key, {}).get("已勾选") for key in ("自动换行", "显示行号")]
            steps = len(ctx["已执行步骤"])
            print(f"  observed checkbox states after {steps} actions: {states}", flush=True)
            if steps == 2 and states == [True, True]:
                yield '{"type":"done","text":"两项均已开启。"}'
            elif (steps == 0 and states == [False, False]) or (steps == 1 and states == [True, False]):
                target = ("自动换行", "显示行号")[steps]
                row = boxes[target]
                yield json.dumps({"type": "click", "id": row["id"]})
            else:
                yield '{"type":"done","text":"缺少测试界面变化。"}'
        elif "滚动" in q:
            yield '{"type":"scroll","x":300,"y":760,"steps":-2}'
        elif "点击" in q:
            yield '{"type":"click","id":1}'
        else:
            yield '{"type":"done","text":"收到修改。"}'

    def select(mode):
        def pick():
            dlg = c.modal
            assert isinstance(dlg, LivePicker)
            assert not dlg.voice.isChecked()
            assert not dlg.alerts.isChecked()
            dlg.source.setCurrentIndex(1)
            assert dlg.source.currentData()[0] == hwnd
            dlg.mode.setCurrentIndex(mode)
            dlg.alerts.setChecked(True)
            dlg.topic.setText("出现测试提示就告诉我")
            dlg.grab().save(str(out / "live-picker.png"))
            dlg.ok.click()

        QTimer.singleShot(130, pick)
        w.live.click()
        assert c.session is not None, errors
        until(lambda: c.session.latest_version >= 3)
        assert c.session.source.hwnd == hwnd
        assert c.session.feed.latest().snapshot.pid == pid

    def read_label():
        assert ours()
        buf = ctypes.create_unicode_buffer(120)
        gui.SendMessage(gui.GetDlgItem(hwnd, 102), win32con.WM_GETTEXT, 120, ctypes.addressof(buf))
        return buf.value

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

    def say(text):
        c.receive_audio("onset", True)
        c.receive_audio("partial", text)
        c.receive_audio("quiet", True)
        c.receive_audio("final", text)
        app.processEvents()

    try:
        assert ours()
        QTest.qWait(280)
        with (
            offline(),
            ExitStack() as environment,
            patch.object(win32api, "SetCursorPos", side_effect=AssertionError("no cursor motion")),
            patch.object(desktop, "_send", side_effect=AssertionError("no injected input")),
            patch.object(providers, "stream", answer),
            patch.object(c.voice, "listen"),
            patch.object(c.voice, "say") as speak,
            patch.object(desktop, "list_windows", lambda: [(hwnd, title)]),
            patch.object(watch, "_monitor_pixels", side_effect=AssertionError("no monitor access")),
            patch("sounddevice.RawInputStream", side_effect=AssertionError("no actual mic")),
            patch("sounddevice.RawOutputStream", side_effect=AssertionError("no actual speaker")),
        ):
            if "--foreground" not in sys.argv:
                print(
                    "Fixture-only mode. Foreground and hit testing simulated. Real UIA handles.",
                    flush=True,
                )
                environment.enter_context(patch.object(gui, "GetForegroundWindow", return_value=hwnd))
                environment.enter_context(
                    patch.object(
                        gui,
                        "SetForegroundWindow",
                        side_effect=AssertionError("no foreground activation"),
                    )
                )
                environment.enter_context(patch.object(desktop, "_guard", side_effect=fixture_guard))
                environment.enter_context(patch.object(desktop, "_check_hit", fixture_hit))
            select(0)
            active = c.session
            assert not calls and w.scope.isVisible()
            gui.SendMessage(gui.GetDlgItem(hwnd, 102), win32con.WM_SETTEXT, 0, "测试提示")
            until(lambda: active.last_note, 5)
            assert len(calls) == 1 and calls[0]["观察条件"] == "出现测试提示就告诉我"
            w.entry.setPlainText("只读问题")
            w.go.click()
            until(lambda: not c.busy)
            assert not c.history and active.dialogue[-1]["content"] == "这是只读回答。"
            w.grab().save(str(out / "live.png"))
            w.end_live.click()
            assert active.closed.is_set() and not active.dialogue and not active.feed.latest()
            assert not c.session and not w.scope.isVisible()
            print(
                "PASS ongoing frames, condition-triggered alert, read-only chat, scope disposal",
                flush=True,
            )
            select(2)
            current = c.session
            w.mic.click()
            c.on_audio("listening", True)
            assert w.sound.isChecked()
            say("慢一点")
            until(lambda: c.busy)
            old = c.generation
            count = current.latest_version
            until(lambda: current.latest_version > count + 1)
            say("点击测试按钮")
            until(lambda: c.pending is not None)
            c.on_message(old, "result", "不应出现")
            assert w.mic.isChecked() and w.entry.isVisible() and c.pending
            w.grab().save(str(out / "live-review.png"))
            old_stop = c.stop
            c.receive_audio("onset", True)
            assert old_stop.is_set()
            say("改成另一个")
            until(lambda: not c.busy)
            assert not c.pending and c.session is current
            recent = str(calls[-1])
            assert "测试按钮" in recent and "尚未执行" in recent
            assert read_label() == "测试提示"
            assert speak.called
            print("PASS interrupt in-flight inference and redirect an unapproved plan", flush=True)

            say("点击测试按钮")
            until(lambda: c.pending is not None)
            w.reject.click()
            assert c.session is current and c.listening and not c.busy and not c.pending
            say("滚动")
            until(lambda: c.pending is not None)
            w.entry.setPlainText("换个要求")
            assert not c.pending and not c.busy
            w.go.click()
            until(lambda: not c.busy)
            QTest.qWait(680)
            assert read_label() == "测试提示"
            say("点击测试按钮")
            until(lambda: c.pending is not None)
            waiting = threading.Event()
            done = threading.Event()

            def block(snap, action, *, stop, **kwargs):
                assert snap.hwnd == hwnd
                waiting.set()
                if stop.wait(2):
                    done.set()

            with patch.object(desktop, "execute", block), patch.object(desktop, "activate"):
                QTest.qWait(120)
                assert ours() and w.approve.isEnabled() and w.approve.isVisible()
                w.approve.click()
                until(lambda: waiting.is_set() or not c.busy, 2)
                assert waiting.is_set(), w.last.toPlainText()
                t = time.monotonic()
                c.receive_audio("onset", True)
                assert done.wait(0.3)
                elapsed = 1000 * (time.monotonic() - t)
                c.receive_audio("partial", "先别按")
                c.receive_audio("final", "先别按，告诉我这个窗口是什么")
                until(lambda: c.session is current and not c.busy and not c.working)
                assert "动作可能仅部分完成" in str(calls[-1])
                assert read_label() == "测试提示" and w.isVisible() and c.listening
                print(
                    f"PASS cancelled auto navigation and interrupted guarded execution in {elapsed:.1f} ms after onset event",
                    flush=True,
                )
            assert ours()
            w.entry.setPlainText("依次开启自动换行和显示行号")
            QTest.qWait(120)
            assert ours()
            w.go.click()
            until(lambda: c.pending is not None or not c.busy)
            assert c.pending and desktop.auto_allowed(c.pending.snapshot, c.pending.action), (
                w.last.toPlainText()
            )
            until(lambda: not c.busy, 8)
            assert ours()
            assert read_label() == "自动换行、显示行号", (
                read_label(),
                w.last.toPlainText(),
                str(current.dialogue[-1]),
            )
            for ident in (106, 107):
                assert gui.SendMessage(gui.GetDlgItem(hwnd, ident), win32con.BM_GETCHECK, 0, 0) == 1
            assert "两项均已开启" in current.dialogue[-1]["content"]
            assert c.session is current and c.listening
            print(
                "PASS two real authorized UI Automation toggles and fresh observations between steps",
                flush=True,
            )
            say("慢点")
            until(lambda: c.busy)
            c.receive_audio("onset", True)
            w.mic.click()
            app.processEvents()
            assert not c.busy and not c.listening
            c.disarm()
            assert not c.session
            assert not errors, errors
            print("PASS rapid mic close + onset; no stale message or shared frame", flush=True)
    finally:
        if ours():
            gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        proc.wait(timeout=4)
        QTimer.singleShot(70, c.quit)
        app.exec()
        c.close()
    assert not errors


if __name__ == "__main__":
    test()
