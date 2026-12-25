"""Opt-in real Explorer folder-view test. No global input, user files or screenshots.

Only windows newly created for an unpredictable test folder are in scope.
Selection never traverses or opens a folder. The child view excludes Explorer's
quick-access pane, address bar and other tabs from NowTime's observation.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
from contextlib import contextmanager
from ctypes import wintypes as wt
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import win32api
import win32con as wc
import win32gui as gui
import win32process
from win32com.shell import shell, shellcon

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nowtime import background, explorer_controls, watch, window_tree
from nowtime import desktop as d

PROJECT = Path(__file__).resolve().parents[1]


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("active", wt.HWND),
        ("focus", wt.HWND),
        ("capture", wt.HWND),
        ("menu", wt.HWND),
        ("move", wt.HWND),
        ("caret", wt.HWND),
        ("caret_box", wt.RECT),
    ]


def _input_state():
    state = _GuiThreadInfo()
    state.cbSize = ctypes.sizeof(state)
    if not ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(state)):
        raise RuntimeError("Cannot obtain foreground thread state")
    return gui.GetForegroundWindow(), state.focus, gui.GetCursorPos(), win32api.GetLastInputInfo()


def _children(hwnd, classname, *, visible=True):
    result = []

    def visit(h, _):
        if gui.GetClassName(h) == classname and (not visible or gui.IsWindowVisible(h)):
            result.append(h)
        return True

    gui.EnumChildWindows(hwnd, visit, None)
    return result


_RECYCLE = r"""
$ErrorActionPreference='Stop'
$base=Join-Path (Get-Location).Path 'build\tmp'
$name=$env:NOWTIME_TEST_DIR
if ($name -cnotmatch '^NowTimeExplorer-[0-9a-f]{16}$'){throw 'Unexpected fixture name'}
$expected=Join-Path $base $name
$resolved=(Resolve-Path -LiteralPath $expected).Path
if ($resolved -cne $expected){throw 'Path mismatch'}
$parent=Get-Item -LiteralPath $resolved -Force
while($parent) {
  if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Unexpected link'}
  $parent=$parent.Parent
}
foreach ($leaf in (Get-ChildItem -LiteralPath $resolved -Force)){
  if (!$leaf.PSIsContainer -or $leaf.Name -notin @('星期一','星期三') -or ($leaf.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Unexpected content'}
  if ((Get-ChildItem -LiteralPath $leaf.FullName -Force | Measure-Object).Count){throw 'Fixture was modified'}
}
$cleanupDir=$resolved
Add-Type -AssemblyName Microsoft.VisualBasic
[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($cleanupDir,'OnlyErrorDialogs','SendToRecycleBin','ThrowException')
if(Test-Path -LiteralPath $cleanupDir){throw 'Fixture was not recycled'}
"""


class ExplorerFixture:
    names = ("星期一", "星期三")

    def __init__(self):
        self.path = PROJECT / "build" / "tmp" / ("NowTimeExplorer-" + uuid4().hex[:16])
        self.root = self.hwnd = self.pid = 0
        self.title = self.shell_title = ""
        self.shell_pid = 0
        self.startup_activated = False
        self.created = False

    def _new_window(self, existing):
        for title in (self.path.name, str(self.path)):
            for tail in ("", " - 文件资源管理器", " - File Explorer", " - Windows Explorer"):
                h = gui.FindWindow("CabinetWClass", title + tail)
                if h and h not in existing and gui.IsWindowVisible(h):
                    pid = win32process.GetWindowThreadProcessId(h)[1]
                    if window_tree.process(pid)[1].casefold() == "explorer":
                        self.shell_title = title + tail
                        return h
        return 0

    def _matches(self):
        h = self.root
        return bool(
            h
            and gui.IsWindow(h)
            and gui.GetClassName(h) == "CabinetWClass"
            and win32process.GetWindowThreadProcessId(h)[1] == self.shell_pid
            and gui.GetWindowText(h) == self.shell_title
        )

    def __enter__(self):
        self.path.mkdir(exist_ok=False)
        self.created = True
        try:
            for name in self.names:
                (self.path / name).mkdir()
            self._open()
            return self
        except BaseException:
            self.close()
            raise

    def _open(self):
        """排除测试前已有的可见窗口，允许 Windows 复用隐藏的预加载宿主。"""
        existing = set()
        gui.EnumWindows(lambda h, _: not gui.IsWindowVisible(h) or existing.add(h) or True, None)
        front = gui.GetForegroundWindow()
        shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_FLAG_NO_UI | 0x100,
            lpVerb="opennewwindow",
            lpFile=str(self.path),
            nShow=wc.SW_SHOWNOACTIVATE,
        )
        deadline = monotonic() + 10
        while monotonic() < deadline:
            if not self.root:
                self.root = self._new_window(existing)
                if self.root:
                    self.shell_pid = win32process.GetWindowThreadProcessId(self.root)[1]
            if self._matches():
                if len(_children(self.root, "ShellTabWindowClass", visible=False)) > 1:
                    raise RuntimeError("Explorer fixture unexpectedly shares a window")
                self.startup_activated |= self.root == gui.GetForegroundWindow() and front != self.root
                for h in _children(self.root, "SHELLDLL_DefView"):
                    try:
                        self.hwnd = h
                        self.pid, self.title = d._target(h)
                        snap = self.snapshot()
                        if all(
                            any(n.name == name and n.role in (50007, 50029) for n in snap.controls)
                            for name in self.names
                        ):
                            return
                    except d.DesktopError:
                        continue
            sleep(0.09)
        raise RuntimeError(
            f"Explorer test view unavailable (new window={bool(self.root)}, child view={bool(self.hwnd)})"
        )

    def _check(self):
        if (
            not self._matches()
            or not self.hwnd
            or not gui.IsChild(self.root, self.hwnd)
            or gui.GetClassName(self.hwnd) != "SHELLDLL_DefView"
            or d._target(self.hwnd) != (self.pid, self.title)
        ):
            raise d.DesktopError("测试目录已切换")

    def source(self):
        self._check()
        return watch.Source(self.hwnd, self.title, self.pid, False)

    def snapshot(self):
        src = self.source()
        with d._session() as api:
            return d._observe(api, self.hwnd, False, expected=src)

    def action(self, snap, index):
        self._check()
        if (snap.hwnd, snap.pid, snap.title) != (self.hwnd, self.pid, self.title):
            raise ValueError("Unexpected target window")
        ids = [
            i
            for i, node in enumerate(snap.controls, 1)
            if node.name == self.names[index] and node.role in (50007, 50029)
        ]
        if len(ids) != 1:
            raise ValueError("Missing or ambiguous fixture item")
        return {"type": "click", "id": ids[0]}

    def selected(self, index):
        snap = self.snapshot()
        with d._session() as api:
            control = d._control(snap, self.action(snap, index))
            node = background._find(api.ElementFromHandle(self.hwnd), api, snap, control, None)
            choice = background._pattern(node, "SelectionItem")
            if not choice:
                raise d.DesktopError("测试文件夹没有选择模式")
            current = bool(choice.CurrentIsSelected)
            if control.selected != current:
                raise RuntimeError("Cached selection out of sync")
            return current

    def close(self):
        if not self.created:
            return
        if self.root and gui.IsWindow(self.root):
            if (
                not self._matches()
                or len(_children(self.root, "ShellTabWindowClass", visible=False)) > 1
            ):
                raise RuntimeError("Test window was repurposed; preserved window and directory")
            gui.PostMessage(self.root, wc.WM_CLOSE, 0, 0)
            until = monotonic() + 4
            while gui.IsWindow(self.root) and monotonic() < until:
                sleep(0.06)
            if gui.IsWindow(self.root):
                raise RuntimeError("Explorer still open; test directory retained")
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _RECYCLE],
            cwd=PROJECT,
            env=dict(
                os.environ,
                NOWTIME_TEST_DIR=self.path.name,
                TMP=str(self.path.parent),
                TEMP=str(self.path.parent),
            ),
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.created = False

    def __exit__(self, *exc):
        self.close()


@contextmanager
def _measure(app, baseline, *, pointer=0):
    """Detect transient activation even if the desktop settles before the check."""
    stop = Event()
    flags = {
        "explorer_foreground": False,
        "explorer_focus": False,
        "input_changed": False,
        "desktop_changed": False,
        "pointer_changed": False,
        "foreground_changed": False,
        "keyboard_changed": False,
        "overlay_activated": False,
        "progress_activated": False,
        "visible_focus_changed": False,
        "read_failed": False,
    }

    def category(hwnd):
        """只记录测试程序、Shell 和其他进程三类归属，不记录真实窗口信息。"""
        if not hwnd:
            return "none"
        if hwnd == pointer:
            return "pointer"
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid == os.getpid():
                return "test-" + gui.GetClassName(hwnd)
            if pid == app.shell_pid:
                return "shell"
        except gui.error:
            return "closed"
        return "other"

    def observe():
        """分开记录整段测试与指针可见时的前台、焦点和输入变化。"""
        try:
            previous = baseline
            while True:
                state = _input_state()
                flags["explorer_foreground"] |= state[0] == app.root
                flags["explorer_focus"] |= bool(
                    state[1] and (state[1] == app.root or gui.IsChild(app.root, state[1]))
                )
                flags["input_changed"] |= baseline[3] != state[3]
                flags["desktop_changed"] |= baseline[:3] != state[:3]
                flags["pointer_changed"] |= baseline[2] != state[2]
                flags["foreground_changed"] |= baseline[0] != state[0]
                flags["keyboard_changed"] |= baseline[1] != state[1]
                flags["overlay_activated"] |= bool(pointer and pointer in state[:2])
                if pointer and previous[:2] != state[:2]:
                    flags["progress_activated"] |= category(state[0]) == "test-OperationStatusWindow"
                    print("Foreground transition", category(previous[0]), category(state[0]),
                          "focus", category(previous[1]), category(state[1]),
                          "visible", bool(gui.IsWindowVisible(pointer)), "input", previous[3] != state[3])
                if pointer and gui.IsWindowVisible(pointer) and previous[3] == state[3]:
                    flags["visible_focus_changed"] |= previous[:2] != state[:2]
                previous = state
                if stop.wait(0.005):
                    break
        except (OSError, gui.error, RuntimeError):
            flags["read_failed"] = True

    thread = Thread(target=observe, daemon=True)
    thread.start()
    try:
        yield flags
    finally:
        stop.set()
        thread.join(timeout=1)
        if thread.is_alive():
            flags["read_failed"] = True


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
