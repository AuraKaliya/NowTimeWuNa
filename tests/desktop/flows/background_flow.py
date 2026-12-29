"""Qt end-to-end background control using real HWNDs on a fixture-only display."""

from nowtime.adapters.windows import monitors
from tests.support.offline import offline
from tests.support.qt import until
import argparse
import base64
import json
import subprocess
import sys
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import win32api
import win32con
import win32gui as gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.adapters.models import compatible as providers
from nowtime.application.conversation import turns
from nowtime.ui.controller import Companion
from nowtime.ui.dialogs import LivePicker, ENGINES
from nowtime.ui.panel import Bubble
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE

out = Path("build")
title = "NowTime · 操作验证"


def test(live=False):
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    cfg = Settings(pos=[1090, 340])
    if not live:
        cfg.profiles = [providers.Provider("离线测试", "https://example.invalid", "sample", "", True)]
    c = Companion(cfg, prefs_path=out / "qa-background.json")
    w = c.panel
    errors = []

    def failed(t, exc, tb):
        sys.__excepthook__(t, exc, tb)
        errors.append(exc)
        if c.modal:
            c.modal.reject()

    sys.excepthook = failed
    proc = subprocess.Popen(
        [sys.executable, "tests/desktop/fixtures/practice.py", "--window", "--no-activate"],
        stdout=subprocess.PIPE,
        text=True,
    )
    hwnd, pid = map(int, proc.stdout.readline().split())

    def ours():
        return (
            gui.IsWindow(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.GetClassName(hwnd) == "NowTimeUiTest"
            and gui.GetWindowText(hwnd) == title
        )

    display = 313
    name = "显示器 1 · 测试工作区"
    with desktop._session():
        rect = desktop._rect(hwnd)
    area = (0, 0, rect[2] - rect[0], rect[3] - rect[1])
    layer = watch._Layer(hwnd, area, (pid, title), True)

    real_stream = providers.stream
    goal = "按控件编号先点击测试按钮，看到 clicked 后勾选显示行号。检查已勾选后结束并回复已开启。"

    def pixels(bounds):
        assert bounds == rect and ours()
        if live:
            # The server only receives a blank test image and the verified fixture controls.
            return Image.new("RGB", area[2:], "white")
        return Image.open(BytesIO(base64.b64decode(desktop._capture(hwnd, bounds)))).convert("RGB")

    calls = []

    def answer(provider, messages, stop):
        system = messages[0]["content"]
        assert "后台自主操作" in system
        text = messages[1]["content"][0]["text"]
        ctx = json.loads(text.splitlines()[0])
        nodes = json.loads(text.splitlines()[-1])["控件"]
        assert nodes and all(n["窗口"] == title for n in nodes)
        names = {n["名称"]: n for n in nodes}
        count = len(ctx["已执行步骤"])
        q = ctx["最新用户话语（优先）"]
        if q == "按键":
            yield '{"type":"key","key":"down"}'
            return
        if q == "再按一次":
            yield json.dumps({"type": "click", "id": names["测试按钮"]["id"]})
            return
        calls.append(count)
        if live:
            expected = {"测试按钮", "等待操作", "clicked", "删除", "自动换行", "显示行号", ""}
            if not (
                ours()
                and provider == providers.PRESETS[0]
                and q == goal
                and set(names) <= expected
                and count < 3
                and calls == list(range(count + 1))
            ):
                raise ValueError("未满足封闭测试条件，拒绝联网。")
            if count == 1 and "clicked" not in names:
                raise ValueError("未看到按钮反馈。")
            if count == 2 and not names["显示行号"].get("已勾选"):
                raise ValueError("未看到勾选状态。")
            reply = "".join(real_stream(provider, messages, stop))
            if stop.is_set():
                return
            a = turns.parse_action(reply)
            if count < 2:
                target = ("测试按钮", "显示行号")[count]
                if a != {"type": "click", "id": names[target]["id"]}:
                    raise ValueError("模型未选中预定的测试控件，本步未执行。")
                print("PASS live selection", count + 1, target, flush=True)
            elif a["type"] != "done":
                raise ValueError("模型未在第二步后结束。")
            else:
                print("PASS live decision finished after fresh observation", flush=True)
            yield reply
            return
        if count == 0:
            yield json.dumps({"type": "click", "id": names["测试按钮"]["id"]})
        elif count == 1:
            assert "clicked" in names
            yield json.dumps({"type": "click", "id": names["显示行号"]["id"]})
        else:
            assert count == 2 and names["显示行号"]["已勾选"]
            yield '{"type":"done","text":"已点测试按钮，显示行号已开启。"}'

    def select():
        dlg = c.modal
        assert isinstance(dlg, LivePicker)
        dlg.source.setCurrentIndex(1)
        dlg.follow.setChecked(True)
        dlg.mode.setCurrentIndex(3)
        dlg.source.setCurrentIndex(2)
        assert not dlg.follow.isChecked() and dlg.mode.currentIndex() == 0
        assert dlg.mode.isEnabled() and dlg.images.isChecked()
        dlg.mode.setCurrentIndex(3)
        QTest.qWait(65)
        dlg.grab().save(str(out / "auto-picker.png"))
        dlg.ok.click()

    try:
        assert ours()
        QTest.qWait(200)
        with (
            nullcontext() if live else offline(),
            patch.object(providers, "stream", answer),
            patch.object(desktop, "list_windows", lambda: [(hwnd, title)]),
            patch.object(watch, "list_monitors", lambda: [(display, name)]),
            patch.object(monitors, "monitor", return_value=(rect, name)),
            patch.object(watch, "_layers", return_value=[layer]),
            patch.object(watch, "_monitor_pixels", side_effect=pixels),
            patch.object(gui, "WindowFromPoint", return_value=hwnd),
            patch.object(
                gui, "SetForegroundWindow", side_effect=AssertionError("focus theft")
            ) as focus,
            patch.object(desktop, "activate", side_effect=AssertionError("foreground")) as activate,
            patch.object(
                win32api, "SetCursorPos", side_effect=AssertionError("mouse movement")
            ) as mouse,
            patch.object(desktop, "_send", side_effect=AssertionError("global input")) as physical,
            patch.object(
                desktop, "execute", side_effect=AssertionError("physical fallback")
            ) as fallback,
            patch("sounddevice.RawInputStream", side_effect=AssertionError("mic")),
            patch("sounddevice.RawOutputStream", side_effect=AssertionError("speaker")),
        ):
            for duration in ("持续", "音画", "任务"):
                dlg = LivePicker(w, c.cfg)
                dlg.show()
                if duration == "音画":
                    dlg.models.setCurrentIndex(dlg.models.findText(ENGINES[0].name))
                    dlg.source.setCurrentIndex(2)
                    dlg.transmit.setChecked(True)
                else:
                    dlg.source.setCurrentIndex(2)
                assert dlg.mode.isEnabled() and dlg.mode.isVisible()
                dlg.mode.setCurrentIndex(3)
                assert dlg.selected_source(True).interactive
                if duration == "任务":
                    dlg.once.setChecked(True)
                    dlg.accept()
                    assert dlg.result_options.once and dlg.result_options.source.monitor == display
                else:
                    if duration == "持续":
                        dlg.accept()
                        assert dlg.result_options.autonomous and not dlg.result_options.mic
                        dlg.show()
                        dlg.source.setCurrentIndex(1)
                        dlg.follow.setChecked(True)
                        dlg.mode.setCurrentIndex(3)
                    QTest.qWait(100)
                    assert dlg.frameGeometry().height() <= dlg.screen().availableGeometry().height()
                    assert dlg.ok.isVisible()
                    dlg.grab().save(str(out / (duration + "-background.png")))
                    dlg.reject()
                dlg.deleteLater()
            QTimer.singleShot(100, select)
            w.live.click()
            s = c.session
            assert s and s.options.autonomous and s.source.interactive and not s.source.follow
            until(lambda: s.latest_version >= 2 or not c.session)
            assert c.session, w.last.toPlainText()
            assert s.feed.latest().snapshot.controls, "All fixture controls hidden"
            # Start only with a real background fixture. Do not force or fake focus.
            until(lambda: gui.GetForegroundWindow() not in (0, hwnd), 2)
            cursor, front = gui.GetCursorPos(), gui.GetForegroundWindow()
            last_input = win32api.GetLastInputInfo()
            w.entry.setPlainText(goal if live else "点击测试按钮，再打开显示行号")
            w.go.click()
            until(lambda: c.pending or not c.busy)
            assert c.pending and w.thumbnail.point and not w.approve.isVisible(), w.last.toPlainText()
            w.grab().save(str(out / ("online-operation.png" if live else "auto-operation.png")))
            until(lambda: not c.busy, 45 if live else 10)
            assert calls == [0, 1, 2] and "已开启" in w.last.toPlainText(), (
                calls,
                w.last.toPlainText(),
            )
            assert gui.SendMessage(gui.GetDlgItem(hwnd, 107), win32con.BM_GETCHECK, 0, 0) == 1
            assert any(
                row.findChild(Bubble).toPlainText() == "已点击「测试按钮」，正在核对结果。" for row in w.messages
            )
            print(
                "PASS two real Win32 steps, fixture display, no approval. Model:",
                "DeepSeek" if live else "mock",
                "system input changed during run:",
                last_input != win32api.GetLastInputInfo(),
                "cursor unchanged:",
                cursor == gui.GetCursorPos(),
                "front unchanged:",
                front == gui.GetForegroundWindow(),
                flush=True,
            )
            QTest.qWait(150)
            w.grab().save(str(out / ("online-complete.png" if live else "auto-complete.png")))
            if not live:
                # 单个选项已经满足，它必须跳过。另一个选项需要真实回读。
                w.entry.setPlainText("分别勾选显示行号、自动换行")
                w.go.click()
                until(lambda: not c.busy, 9)
                assert "已核实 2/2" in w.last.toPlainText(), w.last.toPlainText()
                for ident in (106, 107):
                    assert gui.SendMessage(gui.GetDlgItem(hwnd, ident), win32con.BM_GETCHECK, 0, 0) == 1
                assert calls == [0, 1, 2], "本机明确目标不应请求模型"
                print("PASS local batch, existing value skipped and both controls verified.", flush=True)
            w.entry.setPlainText("再按一次")
            w.go.click()
            until(lambda: c.pending or not c.busy)
            assert c.pending
            c.hold()
            QTest.qWait(450)
            assert not c.working and not c.pending and not w.thumbnail.point
            assert "clicked" not in s.feed.latest().text
            w.entry.setPlainText("按键")
            w.go.click()
            until(lambda: not c.busy)
            assert "焦点" in w.last.toPlainText(), w.last.toPlainText()
            for guard in (focus, activate, mouse, physical, fallback):
                guard.assert_not_called()
            assert not errors
            c.disarm()
            print(
                "PASS interrupted queued click and blocked global key, no foreground fallback.",
                flush=True,
            )
    finally:
        if ours():
            gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        proc.wait(timeout=4)
        QTimer.singleShot(70, c.quit)
        app.exec()
        c.close()
    assert not errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "--live-fixture",
        action="store_true",
        help="Three paid DeepSeek decisions on disposable test controls, no actual monitor.",
    )
    test(parser.parse_args().live_fixture)
