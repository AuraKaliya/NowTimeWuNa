"""Open the real user-facing browser from the picker and verify its local welcome page."""

from __future__ import annotations

from tests.support.paths import PROJECT_ROOT
from tests.apps.fixtures.browser import _reference_window
from tests.apps.fixtures.family import family

import argparse
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import win32con as wc
import win32gui as gui
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


from nowtime.adapters.windows import background, input_focus, watch
from nowtime.adapters.apps.browser import session as web_session
from nowtime.adapters.windows import foreground as d
from nowtime.ui.dialogs import DeepPicker
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE

ROOT = PROJECT_ROOT


def check(browser):
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    os.environ.pop("DEEPSEEK_API_KEY", None)
    with family() as base, ExitStack() as fixtures:

        def choices():
            # Only the owned test process and this dialog's isolated browser.
            rows = [(base.hwnd, base.title)]
            if host := getattr(dialog, "opening", None):
                if host.hwnd and web_session.find(host.hwnd) is host:
                    rows.insert(0, (host.hwnd, d._target(host.hwnd)[1]))
            return rows

        dialog = None
        with (
            patch.object(d, "list_windows", side_effect=choices),
            patch.object(watch, "list_monitors", return_value=[]),
            patch.object(d, "_send", side_effect=AssertionError("physical input")),
        ):
            dialog = DeepPicker(None, Settings())
            dialog.setAttribute(Qt.WA_ShowWithoutActivating)
            dialog.show()
            QTest.qWait(110)
            dialog.web_buttons[int(browser == "edge")].click()
            host = dialog.opening
            try:
                end = monotonic() + 25
                while dialog.web_timer.isActive() and monotonic() < end:
                    app.processEvents()
                    sleep(0.015)
                assert host.ready.is_set() and not host.error, host.error
                assert dialog.source.currentData()[0] == host.hwnd
                assert dialog.text_only.isChecked()
                assert dialog.mode.currentIndex() == 0
                assert "协作浏览器" in dialog.source.currentText()
                dialog.mode.setCurrentIndex(3)
                dialog.peers[0].setCurrentIndex(1)
                dialog.follow.setChecked(True)
                QTest.qWait(360)
                src = dialog.selected_source(False)
                assert src.peers[0].hwnd == base.hwnd
                assert src.follow and src.peers[0].follow and not src.vision
                assert dialog.ok.isVisible()
                assert dialog.grab().save(str(ROOT / "build" / f"workspace-picker-{browser}.png"))
                print(
                    "PASS real browser button, default read-only and text-only, optional peer and follow"
                )
                until = monotonic() + 5
                while monotonic() < until:
                    snap = d.observe(host.hwnd)
                    assert (snap.pid, snap.title) == (src.pid, src.title)
                    assert "NowTime" in snap.title and "协作浏览器" in snap.title
                    matches = [
                        i
                        for i, n in enumerate(snap.controls, 1)
                        if n.role == 50002 and n.name == "显示网格" and not n.checked
                    ]
                    if matches:
                        break
                    app.processEvents()
                    sleep(0.12)
                assert len(matches) == 1, (
                    len(snap.controls),
                    [(n.role, n.checked) for n in snap.controls if "网格" in n.name],
                )
                target = matches[0]
                action = {"type": "click", "id": target}
                if gui.GetForegroundWindow() == host.hwnd:
                    try:
                        background.execute(snap, action)
                    except d.DesktopError as exc:
                        assert "切到其他窗口" in str(exc)
                    else:
                        raise AssertionError("Foreground dispatch must be refused")
                    print("PASS active browser protected")
                    # Use a fresh test window to model leaving the protected browser.
                    # Hiding Chrome can immediately reactivate it on an idle desktop.
                    assert gui.GetForegroundWindow() == host.hwnd
                    fixtures.enter_context(_reference_window())
                    if gui.GetForegroundWindow() == host.hwnd:
                        assert d._target(host.hwnd) == (src.pid, src.title)
                        gui.ShowWindow(host.hwnd, wc.SW_HIDE)
                        sleep(0.35)
                        gui.ShowWindow(host.hwnd, wc.SW_SHOWNOACTIVATE)
                    sleep(0.6)
                state = input_focus.current()
                print(
                    "Background ready",
                    bool(state.foreground),
                    *(
                        d.within(host.hwnd, h)
                        for h in (state.foreground, state.keyboard, state.capture)
                    ),
                )
                snap = d.observe(host.hwnd)
                assert (
                    snap.controls[target - 1].name == "显示网格"
                    and not snap.controls[target - 1].checked
                )
                background.execute(snap, action)
                QTest.qWait(250)
                assert any(n.name == "显示网格" and n.checked for n in d.observe(host.hwnd).controls)
                dialog.populate()
                assert not dialog.source.currentData() and dialog.mode.currentIndex() == 0
                assert not dialog.follow.isChecked() and not dialog.peers[0].currentData()
                print("PASS welcome page action, refresh clears permissions")
            finally:
                dialog.close()
                host.close()
                assert not host.thread.is_alive()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=("chrome", "edge"), default="chrome")
    check(parser.parse_args().browser)
