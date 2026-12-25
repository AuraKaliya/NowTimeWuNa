"""Real localhost socket, Qt and Win32 UIA. No cloud or physical audio devices."""

from tests.native.fixtures.loopback import loopback, send, take
from tests.support.offline import offline
from tests.support.qt import until
import base64
import subprocess
import sys
import threading
import time
import wave
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import win32api
import win32con
import win32gui as gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.adapters.models.live import protocol as native_protocol
from nowtime.adapters.models import compatible as providers
from nowtime.ui.controller import Companion
from nowtime.ui.dialogs import NativePicker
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
    c = Companion(
        Settings(pos=[1090, 340], read_aloud=True, headphones=True), prefs_path=out / "qa-native.json"
    )
    w = c.panel
    w.title.setText("离线自检")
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

    with wave.open(str(out / "voice-asr-test.wav")) as f:
        assert f.getframerate() == 16000 and f.getsampwidth() == 2
        voice = f.readframes(16000 * 4)
    src = np.frombuffer(voice, dtype="<i2")
    reply = np.interp(np.arange(0, len(src), 2 / 3), np.arange(len(src)), src).astype("<i2").tobytes()
    inbox = deque()
    stop = threading.Event()
    overlapped = threading.Event()
    clock = None

    def pump(record, render):
        at = time.monotonic()
        while not stop.is_set():
            buf = bytearray(480)
            render(buf, 240, None, None)
            block = inbox.popleft() if inbox else bytes(320)
            if any(block) and any(buf):
                overlapped.set()
            record(block, 160, None, None)
            at += 0.01
            stop.wait(max(0, at - time.monotonic()))

    def speak():
        inbox.extend(voice[i : i + 320] for i in range(0, 28800, 320))

    def pick():
        dlg = c.modal
        assert isinstance(dlg, NativePicker)
        dlg.secret.setText("temporary-test-secret")
        dlg.engine.setCurrentIndex(1)
        assert not dlg.secret.text()
        dlg.engine.setCurrentIndex(0)
        dlg.source.setCurrentIndex(1)
        assert dlg.source.currentData()[0] == hwnd
        dlg.mode.setCurrentIndex(2)
        with patch.object(native_protocol, "setting", return_value=""):
            dlg.changed()
            dlg.grab().save(str(out / "native-no-key.png"))
            dlg.ok.click()
            assert dlg.isVisible() and not c.native.call
        dlg.changed()
        dlg.grab().save(str(out / "native-picker.png"))
        dlg.secret.setText("temporary-test-secret")
        dlg.ok.click()

    def check_box():
        assert ours()
        return gui.SendMessage(gui.GetDlgItem(hwnd, 106), win32con.BM_GETCHECK, 0, 0)

    def fn(ident, name, args):
        send(peer, {"event_type": "function_call", "name": name, "call_id": ident, "arguments": args})

    def result(ident):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(take, peer, skip_media=True)
            until(task.done, 4)
            row = task.result()
        assert row["event_type"] == "function_result" and row["call_id"] == ident, row.keys()
        return row["result"]

    def captions(who, content, key):
        send(peer, {"event_type": "output.transcript.start", "transcript_id": key, "source": who})
        for a in (content[:2], content[2:]):
            send(peer, {"event_type": "output.transcript.delta", "transcript_id": key, "text": a})
        send(peer, {"event_type": "output.transcript.stop", "transcript_id": key})

    def tone():
        # Existing recorded speech, converted only for the 24 kHz output clock.
        for i in range(0, 96000, 9600):
            send(
                peer,
                {
                    "event_type": "output.audio.append",
                    "data": base64.b64encode(reply[i : i + 9600]).decode("ascii"),
                },
            )

    try:
        assert ours()
        QTest.qWait(360)
        with (
            offline(),
            loopback() as peers,
            patch.object(win32api, "SetCursorPos", side_effect=AssertionError("cursor")),
            patch.object(desktop, "_send", side_effect=AssertionError("input")),
            patch.object(desktop, "list_windows", lambda: [(hwnd, title)]),
            patch.object(watch, "_monitor_pixels", side_effect=AssertionError("display")),
            patch.object(gui, "GetForegroundWindow", return_value=hwnd),
            patch.object(gui, "SetForegroundWindow", side_effect=AssertionError("activation")),
            patch.object(desktop, "_guard", side_effect=fixture_guard),
            patch.object(desktop, "_check_hit", fixture_hit),
            patch("sounddevice.RawInputStream") as mic,
            patch("sounddevice.RawOutputStream") as sink,
            patch("nowtime.adapters.audio.voice._load_model", side_effect=AssertionError("ASR")) as asr,
            patch("nowtime.adapters.audio.voice._Narrator", side_effect=AssertionError("TTS")) as tts,
            patch.object(providers, "stream", side_effect=AssertionError("text provider")) as chat,
        ):
            for stream in (mic, sink):
                stream.return_value.__enter__.return_value.active = True
            w.grab().save(str(out / "native-home.png"))
            QTimer.singleShot(150, pick)
            w.connect_model.click()
            call = c.native.call
            assert call and w.entry.isReadOnly() and not c.history
            c.panel.add("离线自检 · 预录样本与模拟模型。", "hint")
            peer = peers.get(timeout=4)
            hello = take(peer)
            assert hello["event_type"] == "interaction.create" and hello["store"] is False
            assert hello["model"] == "gemini-live-duplex-1" and len(hello["tools"]) == 2
            assert not mic.called
            assert peer.request.headers["x-goog-api-key"] == "temporary-test-secret"
            assert "temporary-test-secret" not in repr(call.engine)
            assert "temporary-test-secret" not in c.prefs_path.read_text(encoding="utf-8")
            send(peer, {"event_type": "interaction.created", "interaction_id": "offline"})
            until(lambda: c.listening, 3)
            clock = threading.Thread(
                target=pump,
                args=(mic.call_args.kwargs["callback"], sink.call_args.kwargs["callback"]),
                daemon=True,
            )
            clock.start()
            until(lambda: call.wire.frames > 0 and call.wire.mic_bytes >= 3200)
            print(
                "PASS explicit native selection, key preflight, 16k PCM and JPEG on loopback",
                flush=True,
            )

            tone()
            until(lambda: c.speaking)
            speak()
            until(lambda: c.near)
            until(lambda: overlapped.is_set())
            captions("model", "我在看这个测试窗口。", "cap1")
            captions("user", "点一下测试按钮。", "user1")
            until(lambda: not inbox and not c.near)
            until(lambda: call.wire.frames >= 2)
            assert call.wire.down_bytes == 96000 and call.wire.mic_bytes > 16000
            print(
                "PASS overlapping voiced capture and playback, live video, no local ASR or TTS",
                flush=True,
            )

            fn("r1", "read_window", {})
            state = result("r1")
            button = next(n for n in state["window"]["控件"] if n["名称"] == "测试按钮")
            fn("a1", "act_window", {"type": "click", "id": button["id"], "ticket": state["ticket"]})
            until(lambda: c.pending is not None, 3)
            QTest.qWait(120)
            w.grab().save(str(out / "native-review.png"))
            previous = c.stop
            tone()
            speak()
            until(lambda: not c.pending and c.near)
            assert previous.is_set() and c.native.call is call and "error" in result("a1")
            captions("user", "稍等，改成勾选自动换行。", "user2")
            until(lambda: not inbox and not c.near)
            fn("late", "act_window", {"type": "click", "id": button["id"], "ticket": state["ticket"]})
            assert "error" in result("late") and not c.pending and check_box() == 0
            print(
                "PASS actual acoustic onset revokes pending approval, rejects stale action ticket",
                flush=True,
            )

            fn("r2", "read_window", {})
            state = result("r2")
            target = next(
                n for n in state["window"]["控件"] if n["名称"] == "自动换行" and "已勾选" in n
            )
            assert target["已勾选"] is False
            count = call.wire.mic_bytes
            frames = call.wire.frames
            tone()
            fn("a2", "act_window", {"type": "click", "id": target["id"], "ticket": state["ticket"]})
            until(lambda: c.pending is not None, 3)
            state = result("a2")
            assert state.get("status") == "executed", str(state.get("error", "no status"))
            assert check_box() == 1 and any(
                n.get("已勾选") and n["名称"] == "自动换行" for n in state["window"]["控件"]
            )
            until(lambda: call.wire.frames > frames)
            assert call.wire.mic_bytes - count > 16000 and c.listening
            captions("model", "自动换行已经打开。", "cap2")
            QTest.qWait(300)
            w.grab().save(str(out / "native-flow.png"))
            print(
                "PASS real UIA toggle via controlled handle, fresh feedback, PCM + JPEG during execution",
                flush=True,
            )

            fn("a3", "act_window", {"type": "click", "id": button["id"], "ticket": state["ticket"]})
            until(lambda: c.pending is not None)
            in_step = threading.Event()
            cancelled = threading.Event()

            def held_action(s, action, *, stop, **_):
                assert (s.hwnd, s.pid) == (hwnd, pid)
                in_step.set()
                if stop.wait(2):
                    cancelled.set()

            with patch.object(desktop, "execute", held_action):
                w.approve.click()
                until(in_step.is_set, 2)
                speak()
                until(cancelled.is_set, 1.5)
                until(lambda: not c.working)
                assert "error" in result("a3") and check_box() == 1
            w.end_live.click()
            assert not c.session and not c.native.call and not w.entry.isReadOnly()
            assert not call.s.feed.latest() and call.closed.is_set()
            assert take(peer, skip_media=True)["event_type"] == "interaction.complete"
            send(peer, {"event_type": "interaction.completed"})
            assert call.wire.wait_closed(3) and call.io.wait_closed()
            assert not call.engine.access.key
            print(
                "PASS cancel in-flight blocking step, clear frames and close duplex session", flush=True
            )
            stop.set()
            clock.join(1)
            assert not clock.is_alive()
            stop.clear()
            inbox.clear()

            def switch_to_qwen():
                dlg = c.modal
                dlg.engine.setCurrentIndex(3)
                dlg.source.setCurrentIndex(1)
                assert dlg.mode.currentIndex() == 0
                dlg.ok.click()

            QTimer.singleShot(120, switch_to_qwen)
            w.native.click()
            other = c.native.call
            assert other and other is not call and other.engine.region and not other.s.options.operate
            peer = peers.get(timeout=4)
            send(peer, {"type": "session.created"})
            setup = take(peer)
            assert setup["type"] == "session.update" and not setup["session"].get("tools")
            send(peer, {"type": "session.updated"})
            until(lambda: c.listening and mic.call_count == 2 and sink.call_count == 2)
            clock = threading.Thread(
                target=pump,
                args=(mic.call_args.kwargs["callback"], sink.call_args.kwargs["callback"]),
                daemon=True,
            )
            clock.start()
            until(lambda: other.wire.frames >= 1)
            assert not w.entry.isReadOnly()
            w.entry.setPlainText("现在看到了什么")
            w.go.click()
            text = take(peer, skip_media=True)
            assert text["item"]["content"][0]["text"] == "现在看到了什么"
            assert take(peer, skip_media=True)["type"] == "response.create"
            send(peer, {"type": "response.created", "response": {"id": "q1"}})
            send(
                peer,
                {"type": "response.audio_transcript.delta", "response_id": "q1", "delta": "切换成功"},
            )
            until(lambda: w.last.toPlainText() == "切换成功")
            c.native.deliver(call, call.epoch, "caption", "旧会话")
            assert w.last.toPlainText() == "切换成功"
            w.mic.click()
            assert not c.session and not c.listening and not c.native.call
            assert other.wire.wait_closed(3) and other.io.wait_closed()
            assert not asr.called and not tts.called and not chat.called and not errors
            print(
                "PASS switch to Qwen audio/video, read-only, typed correction, stale session ignored, mic shutdown",
                flush=True,
            )
    finally:
        stop.set()
        if clock:
            clock.join(1)
        c.silence()
        if ours():
            gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        proc.wait(timeout=4)
        proc.stdout.close()
        QTimer.singleShot(60, c.quit)
        app.exec()
        c.close()
    assert not errors


if __name__ == "__main__":
    test()
