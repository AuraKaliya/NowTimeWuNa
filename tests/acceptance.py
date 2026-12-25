"""Run from the repo with build/venv/Scripts/python.exe tests/acceptance.py.
Optional --live sends ONLY the built-in test greeting and test fixture to DeepSeek.
Uses a real desktop. Short mouse movement inside a disposable test window.
"""

import argparse
import ctypes
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import PropertyMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import win32api
import win32con
import win32gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime import desktop, providers
from nowtime.controller import Companion
from nowtime.dialogs import PickWindow, Preferences
from nowtime.pet import live2d
from nowtime.settings import Settings
from nowtime.style import STYLE

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
out = ROOT / "build"
title = "NowTime · 操作验证"


def until(test, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if test():
            return
        time.sleep(0.015)
    raise AssertionError("timeout")


def mock(provider, messages, stop):
    if messages[0]["content"] == desktop.ACTION_PROMPT:
        content = messages[-1]["content"]
        text = content[0]["text"] if isinstance(content, list) else content
        if '"名称":"clicked"' in text.split("本次观察数据：")[-1]:
            yield '{"type":"done","text":"测试按钮已点击。"}'
        else:
            yield '{"type":"click","id":1}'
    else:
        yield "你好，"
        yield "NowTime。"


@contextmanager
def offline():
    # Fail closed even if the application changes how it imports stream().
    with (
        patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
        patch.object(providers, "stream", mock),
        patch(
            "httpx.AsyncClient.send", side_effect=AssertionError("offline HTTP forbidden")
        ) as transport,
    ):
        yield
        transport.assert_not_called()


def run(opts):
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    cfg = Settings(read_aloud=False)
    cfg.pos = [1000, 380]
    c = Companion(cfg, prefs_path=out / "qa-settings.json")
    w = c.panel
    start = time.monotonic()
    start_pos = None if opts.no_input else win32api.GetCursorPos()
    errors = []

    def error(kind, value, trace):
        errors.append(str(value))
        sys.__excepthook__(kind, value, trace)
        if c.modal:
            c.modal.reject()

    sys.excepthook = error
    proc = None
    try:
        QTest.qWait(460)
        assert c.pet.isValid() and c.pet.model
        first = c.pet.grabFramebuffer()
        assert first.pixelColor(0, 0).alpha() == 0
        assert first.pixelColor(first.width() // 2, first.height() // 2).alpha() > 40
        assert not c.pet.mask().isEmpty() and not c.pet.mask().contains(c.pet.rect().topLeft())
        assert c.pet.mask().contains(c.pet.rect().center())
        assert c.pet.face is not None
        first.save(str(out / "character.png"))
        c.pet.level = 0.8
        QTest.qWait(150)
        assert c.pet.energy > 0.45
        c.pet.level = 0.0
        w.grab().save(str(out / "panel.png"))
        QTest.qWait(370)
        assert c.pet.grabFramebuffer() != first
        print("PASS Cubism transparency and motion", flush=True)

        def preferences():
            dialog = c.modal
            assert isinstance(dialog, Preferences)
            dialog.grab().save(str(out / "preferences.png"))
            dialog.choose.setCurrentIndex(2)
            dialog.ok.click()

        QTimer.singleShot(180, preferences)
        w.settings.click()
        assert c.cfg.provider == providers.PRESETS[2]
        assert Settings.load(c.prefs_path).active == 2

        def restore():
            c.modal.choose.setCurrentIndex(0)
            c.modal.ok.click()

        QTimer.singleShot(180, restore)
        w.settings.click()
        assert c.cfg.provider == providers.PRESETS[0]
        print("PASS provider switching and persistence", flush=True)

        w.entry.setPlainText("仅回复以下短语。你好，NowTime。")
        w.go.click()
        until(lambda: not c.busy, 35)
        assert c.history and "NowTime" in c.history[-1]["content"], w.last.toPlainText()
        w.grab().save(str(out / "greeting.png"))
        print("PASS chat", round(time.monotonic() - start, 2), flush=True)

        old = c.generation
        w.fresh.click()
        c.on_message(old, "chunk", "late")
        assert not c.history and not w.messages
        with patch.object(c.voice, "listen"), patch.object(c.voice, "say") as speak, offline():
            w.mic.click()
            c.on_audio("listening", True)
            w.sound.click()
            c.on_audio("partial", "你好")
            assert w.partial.isVisible() and not c.busy
            c.on_audio("final", "你好")
            until(lambda: not c.busy)
            assert speak.called
            with patch.object(type(c.voice), "pending", new_callable=PropertyMock, return_value=True):
                c.on_audio("speaking", True)
                assert c.speaking and w.go.objectName() == "stop"
                c.cfg.headphones = True
                c.on_audio("partial", "再来")
                assert not c.speaking
            c.on_audio("final", "再来")
            until(lambda: not c.busy)
            assert len(c.history) == 4
            w.sound.click()
            c.dismiss()
            assert not w.mic.isChecked()
        c.open()
        w.fresh.click()
        w.entry.setPlainText("private draft")
        c.busy = True
        c.refresh()
        with patch.object(c, "start") as send:
            w.go.click()
            assert w.entry.toPlainText() == "private draft" and not send.called and not c.busy
        w.entry.clear()
        print(
            "PASS partial, final, TTS dispatch, interruption, stale replies and unsent drafts",
            flush=True,
        )

        # Real streaming decoder with a prerecorded upstream fixture. Never
        # open the user's audio hardware or send the sample text to a real LLM.
        sample = out / "voice-asr-test.wav"
        if sample.exists():
            import wave

            with wave.open(str(sample)) as f:
                blocks = f.readframes(f.getnframes()) + bytes(80000)
            with (
                patch("sounddevice.RawInputStream") as device,
                patch("sounddevice.RawOutputStream", side_effect=AssertionError("no hardware output")),
                patch("sounddevice.query_devices", return_value={"default_samplerate": 16000}),
                offline(),
            ):
                w.mic.click()
                until(lambda: c.listening)
                callback = device.call_args.kwargs["callback"]
                # Match production callback size and real-time pacing. Accelerating
                # a multi-second recording can overrun the bounded input FIFO on
                # loaded GPUs while Qt is rendering the character.
                from nowtime.duplex import FRAME, FRAME_BYTES

                deadline = time.monotonic()
                for i in range(0, len(blocks), FRAME_BYTES):
                    callback(blocks[i : i + FRAME_BYTES], FRAME, None, None)
                    deadline += 0.010
                    app.processEvents()
                    time.sleep(max(0, deadline - time.monotonic()))
                print(
                    f"  recorded fixture turns {len(c.history) // 2}, mic {c.listening}, busy {c.busy}",
                    flush=True,
                )
                until(lambda: len(c.history) >= 4 and not c.busy)
                assert "MONDAY" in c.history[0]["content"]
                assert "星期三" in c.history[-2]["content"]
                w.mic.click()
                w.fresh.click()
                print(
                    "PASS recorded speech -> ASR -> two conversational turns with offline reply",
                    flush=True,
                )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "tests/test_desktop.py"), "--window"],
            stdout=subprocess.PIPE,
            text=True,
        )
        hwnd, pid = map(int, proc.stdout.readline().split())

        def check_fixture():
            return (
                win32gui.IsWindow(hwnd)
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32gui.GetClassName(hwnd) == "NowTimeUiTest"
                and win32gui.GetWindowText(hwnd) == title
            )

        assert check_fixture()
        QTest.qWait(350)

        def read_label():
            buf = ctypes.create_unicode_buffer(128)
            win32gui.SendMessage(
                win32gui.GetDlgItem(hwnd, 102), win32con.WM_GETTEXT, 128, ctypes.addressof(buf)
            )
            return buf.value

        def select():
            dlg = c.modal
            assert isinstance(dlg, PickWindow)
            assert not dlg.vision.isChecked()
            dlg.windows.setCurrentIndex(dlg.windows.findText(title))
            assert dlg.windows.currentData()[0] == hwnd
            if opts.vision or not opts.live:
                dlg.vision.setChecked(True)
            dlg.grab().save(str(out / "selector.png"))
            dlg.ok.click()

        with patch.object(desktop, "list_windows", lambda: [(hwnd, title)]):
            QTimer.singleShot(200, select)
            w.screen.click()
            old = c.generation
            w.target.click()
            assert not c.target
            QTimer.singleShot(140, select)
            w.screen.click()
            c.on_message(old, "proposal", object())
            c.on_message(old, "executed", "late")
            assert c.pending is None and not c.steps
        assert c.target and c.target.hwnd == hwnd
        assert check_fixture()
        w.entry.setPlainText("点击一次测试按钮。如果标签为 clicked，说明操作已经成功，结束任务。")
        w.go.click()
        until(lambda: c.pending or not c.busy, 45)
        assert c.pending, w.last.toPlainText()
        assert read_label() == "等待操作"
        assert check_fixture() and c.pending.snapshot.hwnd == hwnd and c.pending.snapshot.pid == pid
        assert c.pending.action.get("type") == "click" and "测试按钮" in c.pending.summary, (
            c.pending.summary
        )
        QTest.qWait(250)
        w.grab().save(str(out / "review.png"))
        print("PASS proposal review, no action before confirmation", flush=True)
        if opts.no_input:
            w.reject.click()
            assert not c.target and not c.pending and read_label() == "等待操作"
            print("PASS rejected single action; native mouse input disabled", flush=True)
        else:
            # Generate a real confirmation gesture only if Windows locates our
            # own confirmation panel at this exact native screen point.
            panel_handle = int(w.winId())
            pos = w.approve.mapTo(w, w.approve.rect().center())
            ratio = w.devicePixelRatioF()
            point = win32gui.ClientToScreen(
                panel_handle, (round(pos.x() * ratio), round(pos.y() * ratio))
            )
            assert win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2) == panel_handle
            assert c.pending and check_fixture()
            win32api.SetCursorPos(point)
            if win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2) != panel_handle:
                raise AssertionError("Test confirmation became obscured")
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
            until(lambda: not c.pending, 2)
            c.execute()  # an accidental second activation must do nothing
            until(lambda: not c.busy or c.pending, 45)
            assert read_label() == "clicked", w.last.toPlainText()
            assert not c.target and not c.pending and not c.history, w.last.toPlainText()
            assert w.last.objectName() == "hint" and "停止共享" in w.last.toPlainText(), (
                w.last.toPlainText()
            )
            print("PASS action, re-observation and task termination", flush=True)
        c.reset()
        w.entry.setPlainText("A" * 300)
        w.add("A" * 300)
        QTest.qWait(90)
        assert w.last.verticalScrollBar().maximum() == 0 and w.last.horizontalScrollBar().maximum() == 0
        assert not errors, errors
    finally:
        if proc and proc.poll() is None:
            if check_fixture():
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            proc.wait(timeout=4)
        if start_pos is not None:
            win32api.SetCursorPos(start_pos)
        QTimer.singleShot(90, c.quit)
        app.exec()
        c.close()
        assert not errors, errors
    print("PASS clean shutdown", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--vision", action="store_true")
    parser.add_argument(
        "--no-input", action="store_true", help="Reject the single-step plan without moving the pointer"
    )
    opts = parser.parse_args()
    if opts.live:
        run(opts)
    else:
        with offline():
            run(opts)
