"""使用受控千问回环、模拟麦克风和专用窗口验证工具与改口。"""

from tests.native.fixtures.loopback import loopback, send, take
from tests.support.offline import offline
from tests.support.qt import until
import json
import subprocess
import sys
import threading
import time
import wave
from collections import deque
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
from nowtime.adapters.models.live import protocol as native_protocol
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
    c = Companion(
        Settings(pos=[1090, 340]), prefs_path=out / "qa-native.json"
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
    inbox = deque()
    stop = threading.Event()
    clock = None

    def pump(record):
        at = time.monotonic()
        while not stop.is_set():
            block = inbox.popleft() if inbox else bytes(320)
            record(block, 160, None, None)
            at += 0.01
            stop.wait(max(0, at - time.monotonic()))

    def speak():
        inbox.extend(voice[i : i + 320] for i in range(0, 28800, 320))

    def pick():
        dlg = c.modal
        assert isinstance(dlg, LivePicker)
        dlg.models.setCurrentIndex(dlg.models.findText(native_protocol.ENGINES[0].name))
        dlg.secret.setText("temporary-test-secret")
        dlg.models.setCurrentIndex(dlg.models.findText(native_protocol.ENGINES[1].name))
        assert not dlg.secret.text()
        dlg.models.setCurrentIndex(dlg.models.findText(native_protocol.ENGINES[2].name))
        dlg.source.setCurrentIndex(1)
        assert dlg.source.currentData()[0] == hwnd
        dlg.transmit.setChecked(True)
        dlg.mode.setCurrentIndex(2)
        with patch.object(native_protocol, "setting", return_value=""):
            dlg.connection_info()
            dlg.grab().save(str(out / "native-no-key.png"))
            dlg.ok.click()
            assert dlg.isVisible() and not c.native.call
        dlg.connection_info()
        dlg.grab().save(str(out / "native-picker.png"))
        dlg.secret.setText("temporary-test-secret")
        dlg.ok.click()

    def check_box():
        assert ours()
        return gui.SendMessage(gui.GetDlgItem(hwnd, 106), win32con.BM_GETCHECK, 0, 0)

    def fn(ident, name, args):
        send(peer, {"type": "response.created", "response": {"id": ident}})
        send(peer, {"type": "response.function_call_arguments.done", "response_id": ident,
                    "call_id": ident, "name": name, "arguments": json.dumps(args)})
        send(peer, {"type": "response.done", "response": {"id": ident, "status": "completed"}})

    def result(ident):
        from concurrent.futures import ThreadPoolExecutor

        def read():
            while True:
                packet = take(peer, skip_media=True)
                if packet["type"] == "conversation.item.create":
                    return packet["item"]

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(read)
            until(future.done, 4)
            item = future.result()
        assert item["type"] == "function_call_output" and item["call_id"] == ident
        value = json.loads(item["output"])
        if value.get("status") != "interrupted":
            assert take(peer, skip_media=True)["type"] == "response.create"
            send(peer, {"type": "response.created", "response": {"id": "next" + ident}})
            send(peer, {"type": "response.done", "response": {"id": "next" + ident, "status": "completed"}})
            QTest.qWait(80)
        return value

    def utterance(ident, words):
        send(peer, {"type": "input_audio_buffer.speech_started", "item_id": ident})
        send(peer, {"type": "conversation.item.input_audio_transcription.delta",
                    "item_id": ident, "text": "", "stash": words})
        until(lambda: c.near and w.thumbnail.point is not None, 4)
        send(peer, {"type": "input_audio_buffer.speech_stopped", "item_id": ident})
        send(peer, {"type": "conversation.item.input_audio_transcription.completed",
                    "item_id": ident, "transcript": words})
        until(lambda: not c.near and call.gate.final_text == words)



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
            patch.object(providers, "stream", side_effect=AssertionError("text provider")) as chat,
        ):
            for stream in (mic, sink):
                stream.return_value.__enter__.return_value.active = True
            w.grab().save(str(out / "native-home.png"))
            QTimer.singleShot(150, pick)
            w.live.click()
            call = c.native.call
            assert call and w.entry.isReadOnly() and not c.history
            c.panel.add("离线自检 · 预录样本与模拟模型。", "hint")
            peer = peers.get(timeout=4)
            assert not mic.called
            assert peer.request.headers["authorization"] == "Bearer temporary-test-secret"
            send(peer, {"type": "session.created"})
            hello = take(peer)
            assert hello["type"] == "session.update"
            assert hello["session"]["modalities"] == ["text"] and len(hello["session"]["tools"]) == 2
            assert not mic.called
            assert "temporary-test-secret" not in repr(call.engine)
            assert "temporary-test-secret" not in c.prefs_path.read_text(encoding="utf-8")
            send(peer, {"type": "session.updated", "session": {"modalities": ["text"]}})
            until(lambda: c.listening, 3)
            clock = threading.Thread(
                target=pump,
                args=(mic.call_args.kwargs["callback"],),
                daemon=True,
            )
            clock.start()
            until(lambda: call.wire.frames > 0 and call.wire.mic_bytes >= 3200)
            print(
                "PASS explicit native selection, key preflight, 16k PCM and JPEG on loopback",
                flush=True,
            )

            speak()
            until(lambda: c.near)
            until(lambda: not inbox and not c.near, 5)
            utterance("u1", "点一下测试按钮。")
            until(lambda: call.wire.frames >= 2)
            assert not sink.called and call.wire.mic_bytes > 16000

            fn("r1", "read_window", {})
            state = result("r1")
            button = next(n for n in state["window"]["控件"] if n["名称"] == "测试按钮")
            fn("a1", "act_window", {"type": "click", "id": button["id"], "ticket": state["ticket"]})
            until(lambda: c.pending is not None, 3)
            QTest.qWait(120)
            w.grab().save(str(out / "native-review.png"))
            previous = c.stop
            speak()
            until(lambda: not c.pending and c.near)
            assert previous.is_set() and c.native.call is call and result("a1")["status"] == "interrupted"
            until(lambda: not inbox and not c.near)
            utterance("u2", "稍等，改成勾选自动换行。")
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
            fn("a2", "act_window", {"type": "click", "id": target["id"], "ticket": state["ticket"]})
            until(lambda: c.pending is not None, 3)
            state = result("a2")
            assert state.get("status") == "executed", str(state.get("error", "no status"))
            assert check_box() == 1 and any(
                n.get("已勾选") and n["名称"] == "自动换行" for n in state["window"]["控件"]
            )
            until(lambda: call.wire.frames > frames)
            assert call.wire.mic_bytes - count > 16000 and c.listening
            send(peer, {"type": "response.created", "response": {"id": "cap2"}})
            send(peer, {"type": "response.text.delta", "response_id": "cap2", "delta": "自动换行已经打开。"})
            send(peer, {"type": "response.done", "response": {"id": "cap2", "status": "completed"}})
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
                assert result("a3")["status"] == "interrupted" and check_box() == 1
            w.end_live.click()
            assert not c.session and not c.native.call and not w.entry.isReadOnly()
            assert not call.s.feed.latest() and call.closed.is_set()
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
                dlg.models.setCurrentIndex(dlg.models.findText(native_protocol.ENGINES[3].name))
                dlg.source.setCurrentIndex(1)
                dlg.transmit.setChecked(True)
                assert dlg.mode.currentIndex() == 0
                dlg.ok.click()

            QTimer.singleShot(120, switch_to_qwen)
            w.live.click()
            other = c.native.call
            assert other and other is not call and other.engine.region and not other.s.options.operate
            peer = peers.get(timeout=4)
            send(peer, {"type": "session.created"})
            setup = take(peer)
            assert setup["type"] == "session.update" and not setup["session"].get("tools")
            send(peer, {"type": "session.updated", "session": {"modalities": ["text"]}})
            until(lambda: c.listening and mic.call_count == 2 and not sink.called)
            clock = threading.Thread(
                target=pump,
                args=(mic.call_args.kwargs["callback"],),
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
                {"type": "response.text.delta", "response_id": "q1", "delta": "切换成功"},
            )
            until(lambda: w.last.toPlainText() == "切换成功")
            c.native.deliver(call, call.epoch, "caption", "旧会话")
            assert w.last.toPlainText() == "切换成功"
            w.mic.click()
            assert not c.session and not c.listening and not c.native.call
            assert other.wire.wait_closed(3) and other.io.wait_closed()
            assert not asr.called and not sink.called and not chat.called and not errors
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
