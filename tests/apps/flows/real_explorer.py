"""Opt-in real Explorer folder-view test. No global input, user files or screenshots.

Only windows newly created for an unpredictable test folder are in scope.
Selection never traverses or opens a folder. The child view excludes Explorer's
quick-access pane, address bar and other tabs from NowTime's observation.
"""

from __future__ import annotations

from tests.apps.fixtures.explorer import ExplorerFixture, _input_state, _measure

import argparse
from dataclasses import replace
from time import monotonic, sleep
from unittest.mock import patch

import win32api
import win32gui as gui

from nowtime.adapters.windows import background
from nowtime.adapters.apps.explorer import controls as explorer_controls
from nowtime.adapters.windows import foreground as d


def verify(*, strict=False):
    with ExplorerFixture() as app:
        print("Explorer ready", "active at startup", app.startup_activated, flush=True)
        end = monotonic() + 9
        while gui.GetForegroundWindow() == app.root and monotonic() < end:
            sleep(0.08)
        if gui.GetForegroundWindow() == app.root:
            raise RuntimeError("Explorer still active after launch; stopped before background action")
        snap = app.snapshot()
        with d._session() as api:
            pane = api.ElementFromHandle(app.hwnd)
            if not explorer_controls.safe_view(snap, pane):
                raise RuntimeError("Explorer view not recognized")
            if any(
                explorer_controls.safe_view(wrong, pane)
                for wrong in (replace(snap, pid=0), replace(snap, title="shell"))
            ):
                raise RuntimeError("Unsafe identity accepted")
        if strict:
            deadline = monotonic() + 30
            while (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF < 750:
                if monotonic() > deadline:
                    raise RuntimeError("No idle interval available")
                sleep(0.1)
        start = _input_state()
        for index in (0, 1):
            snap = app.snapshot()
            action = app.action(snap, index)
            before = _input_state()
            if strict and (not before[1] or before != start):
                raise RuntimeError("Need stable keyboard focus")
            if before[0] == app.root:
                raise RuntimeError("Explorer not in background")
            with (
                _measure(app, before) as changes,
                patch.object(d, "_send", side_effect=AssertionError("global input")),
                patch.object(gui, "SetForegroundWindow", side_effect=AssertionError("foreground")),
                patch.object(win32api, "SetCursorPos", side_effect=AssertionError("cursor")),
            ):
                background.execute(snap, action)
                sleep(0.14)
                after = _input_state()
            selected = app.selected(index) and not app.selected(1 - index)
            print(
                "Selection",
                index,
                selected,
                "same foreground, keyboard, cursor, input tick",
                tuple(a == b for a, b in zip(before, after, strict=True)),
                changes,
                flush=True,
            )
            if changes["explorer_foreground"] or changes["explorer_focus"] or changes["read_failed"]:
                raise RuntimeError("Explorer activated or focus telemetry unavailable")
            if strict and (start != after or changes["desktop_changed"] or changes["input_changed"]):
                raise RuntimeError("Strict idle comparison failed")
            if not selected or after[0] == app.root or (before[3] == after[3] and before != after):
                raise RuntimeError("Background selection not verified")
    print("PASS closed and recycled Explorer fixture")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Wait for idle input and require unchanged focus and cursor over both steps.",
    )
    verify(strict=parser.parse_args().strict)
