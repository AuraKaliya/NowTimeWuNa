"""建立专用文件夹、资源管理器窗口和输入状态测量。"""

from __future__ import annotations

from nowtime.adapters.windows import controls as uia
from tests.support.paths import PROJECT_ROOT
import ctypes
import os
import subprocess
from contextlib import contextmanager
from ctypes import wintypes as wt
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4
import win32api
import win32con as wc
import win32gui as gui
import win32process
from win32com.shell import shell, shellcon
from nowtime.adapters.windows import watch, window_tree
from nowtime.adapters.windows import foreground as d


PROJECT = PROJECT_ROOT


def _open_background(path):
    """向桌面 Shell 请求单独的非激活浏览窗口，绝不导航现有个人文件夹。"""
    import pythoncom
    from win32com.client import dynamic

    windows = dynamic.Dispatch("Shell.Application").Windows()
    # 动态分派需要给 HWND 输出占位传整数，不能传 PyOleMissing。
    desktop = windows.FindWindowSW(pythoncom.Empty, pythoncom.Empty, shellcon.SWC_DESKTOP,
                                   0, shellcon.SWFO_NEEDDISPATCH)
    if isinstance(desktop, tuple):
        desktop = desktop[0]
    if not desktop:
        raise RuntimeError("未找到系统桌面服务，未打开专用目录。")
    provider = desktop._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
    browser = provider.QueryService(shell.SID_STopLevelBrowser, shell.IID_IShellBrowser)
    pidl = shell.SHParseDisplayName(str(path), 0)[0]
    # ShObjIdl_core.h 中的 SBSP_ACTIVATE_NOFOCUS，当前 pywin32 未导出此常量。
    browser.BrowseObject(pidl, shellcon.SBSP_NEWBROWSER | 0x00080000)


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


class FolderWindowTimeout(RuntimeError):
    """仅记录准备阶段，不记录窗口名或文件路径。"""


class FolderViewTimeout(RuntimeError):
    """已发现新窗口，未发现授权列表。"""


class FolderItemsTimeout(RuntimeError):
    """已发现列表，但未核实项目身份。"""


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
        last = win32api.GetLastInputInfo()
        _open_background(self.path)
        shown = False
        # Shell 的预加载宿主可能在首个文件视图就绪前换窗。只重查首次请求，
        # 不再发打开目录的命令，也不把测试前已经可见的窗口纳入范围。
        deadline = monotonic() + 18
        while monotonic() < deadline:
            if last != win32api.GetLastInputInfo():
                raise RuntimeError("等待期间检测到实际输入，停止文件夹准备。")
            if self.root and not self._matches() and not gui.IsWindow(self.root):
                self.root = self.hwnd = self.shell_pid = 0
            if not self.root:
                self.root = self._new_window(existing)
                if self.root:
                    self.shell_pid = win32process.GetWindowThreadProcessId(self.root)[1]
            if self._matches():
                if len(_children(self.root, "ShellTabWindowClass", visible=False)) > 1:
                    raise RuntimeError("Explorer fixture unexpectedly shares a window")
                self.startup_activated |= self.root == gui.GetForegroundWindow() and front != self.root
                if not shown and gui.IsIconic(self.root):
                    # 只显示已验证的本次新窗口，不能更改既有窗口或在接管后继续。
                    if last != win32api.GetLastInputInfo() or not self._matches():
                        raise RuntimeError("测试窗口或用户输入已改变，已停止。")
                    gui.ShowWindow(self.root, wc.SW_SHOWNOACTIVATE)
                    shown = True
                    continue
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
        if not self.root:
            raise FolderWindowTimeout("未取得专用目录的新宿主。")
        if not self.hwnd:
            raise FolderViewTimeout("专用文件视图未就绪。")
        raise FolderItemsTimeout("文件列表未完整出现。")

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
            node = uia.find(api.ElementFromHandle(self.hwnd), api, snap, control, None)
            choice = uia.pattern(node, "SelectionItem")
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
