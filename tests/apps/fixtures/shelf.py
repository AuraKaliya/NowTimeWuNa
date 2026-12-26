"""TASK-002 专用资源管理器。规划只能选择本轮文件与目标组合，不接受路径。"""

from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import stat
import subprocess
from time import monotonic, sleep

import win32con as wc
import win32gui as gui

from nowtime.adapters.apps.explorer import file_tasks, files
from nowtime.adapters.windows import input_focus
from nowtime.core.observation import DesktopError, Frame
from tests.apps.fixtures.explorer import ExplorerFixture, PROJECT, _children
from tests.apps.flows.live_file_tasks import _plain


FOLDERS = ("复核", "归档")
SAMPLES = {"蓝图.txt": b"Blueprint-A17", "预算.txt": b"Budget-B42", "清单.txt": b"Manifest-C63"}
EXISTING = ("复核", "预算.txt")
_VERBS = {"copy": "复制", "move": "移动"}


_RECYCLE = r"""
$ErrorActionPreference = 'Stop'
$name = $env:NOWTIME_SHELF
if ($name -cnotmatch '^NowTimeExplorer-[0-9a-f]{16}$') { throw 'Invalid sample' }
$expected = Join-Path (Get-Location).Path ('build\tmp\' + $name)
$cleanupDir = (Resolve-Path -LiteralPath $expected).Path
if ($cleanupDir -cne $expected) { throw 'Unexpected sample path' }
$node = Get-Item -LiteralPath $cleanupDir -Force
while ($node) {
    if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link' }
    $node = $node.Parent
}
$samples = @{'蓝图.txt'='Blueprint-A17'; '预算.txt'='Budget-B42'; '清单.txt'='Manifest-C63'}
function Test-ShelfSample($item, $folder) {
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Name -cnotin $samples.Keys -or $item.Length -gt 16) { throw 'Unknown sample' }
    $content = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($item.FullName))
    $wanted = $samples[$item.Name]
    if ($env:NOWTIME_SHELF_CONFLICT -eq '1' -and $folder -ceq '复核' -and $item.Name -ceq '预算.txt') {
        $wanted = 'Original-B01'
    }
    if ($content -cne $wanted) { throw 'Unexpected sample content' }
}
foreach ($item in (Get-ChildItem -LiteralPath $cleanupDir -Force)) {
    if (!$item.PSIsContainer) { Test-ShelfSample $item ''; continue }
    if ($item.Name -cnotin @('复核','归档') -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected sample folder' }
    foreach ($sample in (Get-ChildItem -LiteralPath $item.FullName -Force)) {
        Test-ShelfSample $sample $item.Name
    }
}
Add-Type -AssemblyName Microsoft.VisualBasic
[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($cleanupDir,'OnlyErrorDialogs','SendToRecycleBin','ThrowException')
if (Test-Path -LiteralPath $cleanupDir) { throw 'Sample was not recycled' }
"""


class _View(ExplorerFixture):
    """为真实文件视图准备三个不同的测试文件和两个接收目录。"""

    names = FOLDERS

    def __init__(self, conflict):
        """只保存本轮专用目录的文件身份。"""
        super().__init__()
        self.conflict = conflict
        self.folders = {}
        self.expected = {}

    def seed(self):
        """在打开窗口前绑定目录和原件，冲突副本具有独立内容与身份。"""
        self.folders = {k: _plain(self.path / k) for k in ("", *FOLDERS)}
        samples = {("", name): value for name, value in SAMPLES.items()}
        if self.conflict:
            samples[EXISTING] = b"Original-B01"
        for key, value in samples.items():
            path = self.path.joinpath(*key)
            with path.open("xb") as stream:
                stream.write(value)
            self.expected[key] = _plain(path)

    def _open(self):
        """先创建数据，再交由资源管理器显示。"""
        self.seed()
        super()._open()

    def close(self):
        """保留被接管的窗口。只回收本轮已确认的专用目录和样本。"""
        if not self.created:
            return
        if self.root and gui.IsWindow(self.root):
            if not self._matches() or len(_children(self.root, "ShellTabWindowClass", visible=False)) > 1:
                raise RuntimeError("专用资源管理器已被接管，保留现场。")
            gui.PostMessage(self.root, wc.WM_CLOSE, 0, 0)
            until = monotonic() + 4
            while gui.IsWindow(self.root) and monotonic() < until:
                sleep(.05)
            if gui.IsWindow(self.root):
                raise RuntimeError("专用窗口未关闭，保留现场。")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _RECYCLE],
                       cwd=PROJECT, env=dict(os.environ, NOWTIME_SHELF=self.path.name,
                                             NOWTIME_SHELF_CONFLICT=str(int(self.conflict)),
                                             TMP=str(self.path.parent), TEMP=str(self.path.parent)),
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.created = False


def _intact(path, expected, value):
    """即使内容相同，也不承认被替换的原件或额外硬链接。"""
    info = _plain(path)
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and os.path.samestat(info, expected)
            and info.st_size == len(value) and info.st_mtime_ns == expected.st_mtime_ns
            and path.read_bytes() == value)


class _Submission:
    """文件执行器调用系统写接口之前，最后核对整份专用现场及取消信号。"""

    def __init__(self, port, stop):
        self.port, self.stop = port, stop
        self.is_set, self.wait = stop.is_set, stop.wait
        self.issued = False

    def before_write(self):
        """只允许一次实际写入。保留调用方原有的停止和提交检查。"""
        if self.issued or self.is_set() or not self.port.verify()["intact"]:
            raise DesktopError("提交许可或文件现场已变化。")
        input_focus.require_background(self.port.hwnd)
        if hasattr(self.stop, "before_write"):
            self.stop.before_write()
        if self.is_set():
            raise DesktopError("文件操作已取消。")
        self.issued = True


class Shelf:
    """每次仅从原 Shell 窗口的可见文件行中选择一个待执行的文件操作。"""

    def __init__(self, view):
        """同一时间仅允许一个规划步骤，菜单不跨提交使用。"""
        self.view = view
        self.hwnd = view.root
        self.startup_activated = view.startup_activated
        self.previous = None
        self.choices = {}

    def validate(self):
        """绑定唯一标签、列表、原目录身份及全部可写目录，禁止跨出专用工作区。"""
        view = self.view
        view._check()
        if (not view.created or self.hwnd != view.root
                or len(_children(view.root, "ShellTabWindowClass", visible=False)) > 1):
            raise DesktopError("文件任务窗口或标签发生变化。")
        for parent in reversed(view.path.parents):
            _plain(parent)
        for name, expected in view.folders.items():
            info = _plain(view.path / name)
            if not stat.S_ISDIR(info.st_mode) or not os.path.samestat(expected, info):
                raise DesktopError("文件任务目录身份发生变化。")

    def verify(self):
        """枚举磁盘中的实际落点，只向上游返回已知名称与独立校验结果。"""
        self.validate()
        view = self.view
        found = {}
        extra = False
        for folder in ("", *FOLDERS):
            for path in (view.path / folder).iterdir():
                if not folder and path.name in FOLDERS:
                    continue
                key = folder, path.name
                if path.name not in SAMPLES or not stat.S_ISREG(_plain(path).st_mode):
                    extra = True
                    continue
                found[key] = path
                expected = view.expected.get(key)
                value = b"Original-B01" if view.conflict and key == EXISTING else SAMPLES[path.name]
                if not expected or not _intact(path, expected, value):
                    extra = True
        intact = not extra and found.keys() == view.expected.keys()
        return {**{folder or "root": sorted(k for f, k in found if f == folder)
                   for folder in ("", *FOLDERS)}, "extra": not intact, "intact": intact}

    def _snapshot(self, names, stop=None):
        """移动后等待列表刷新，兼容隐藏扩展名，不用旧行号代替当前行。"""
        until = monotonic() + 4
        while monotonic() < until:
            if stop is not None and stop.is_set():
                raise DesktopError("观察文件列表期间已取消。")
            snap = self.view.snapshot()
            rows = sorted(n.name for n in snap.controls if n.role in (50007, 50029)
                          and n.enabled and not n.blocked)
            if rows in (sorted([*FOLDERS, *names]), sorted([*FOLDERS, *(Path(x).stem for x in names)])):
                return replace(snap, activity=input_focus.activity(snap))
            sleep(.08)
        raise DesktopError("文件列表未能与独立磁盘读数对应。")

    def observe(self):
        """交付所有当前可选组合和各位置真实件名。冲突目录仍可见但没有覆盖动作。"""
        self.previous, self.choices = None, {}
        state = self.verify()
        if not state["intact"]:
            raise DesktopError("文件任务出现计划外变化。")
        self.previous = self._snapshot(state["root"])
        actions = []
        for name in state["root"]:
            for folder in FOLDERS:
                if name in state[folder]:
                    continue
                for verb, label in _VERBS.items():
                    key = f"{verb}:{name}:{folder}"
                    self.choices[key] = (verb, name, folder)
                    actions.append({"id": key, "label": f"{label}{name}至{folder}"})
        return {k: state[k] for k in ("root", *FOLDERS)} | {"actions": actions}

    def perform(self, action, value, stop):
        """从已展示的组合生成受限单步，提交前重新绑定文件和目录，操作交给产品执行器。"""
        if stop.is_set() or type(action) is not str or value != "" or action not in self.choices:
            raise DesktopError("文件操作已取消或未获准。")
        verb, name, folder = self.choices[action]
        snap = self.previous
        self.previous, self.choices = None, {}
        state = self.verify()
        if not state["intact"] or snap.activity.blocks(snap.hwnd, snap.created):
            raise DesktopError("文件现场改变或用户正在操作。")
        route = input_focus.require_background(self.hwnd)
        frame = Frame(1, snap.created, True, None, "", snap, snap.rect, autonomous=True)
        plan = file_tasks.direct_plan(frame, f"把{name}{_VERBS[verb]}到{folder}")
        if (not isinstance(plan, file_tasks.NamedFile) or plan.action["type"] != verb
                or "to_id" not in plan.action or Path(plan.identity.path) != self.view.path / name):
            raise DesktopError("无法绑定专用文件行。")
        plan = file_tasks.rebind(plan, self._snapshot(state["root"], stop))
        original = self.view.expected["", name]
        if (plan.identity.device, plan.identity.inode) != (original.st_dev, original.st_ino):
            raise DesktopError("源文件身份发生变化。")
        if stop.is_set() or plan.snapshot.activity.blocks(snap.hwnd, snap.created):
            raise DesktopError("文件提交前已取消或现场变化。")
        permit = _Submission(self, stop)
        try:
            _, verified = files.execute(plan, permit, with_evidence=True)
        finally:
            input_focus.verify(route, input_focus.current(), self.hwnd)
        target = _plain(self.view.path / folder / name)
        if not permit.issued or not verified or (verb == "move") != os.path.samestat(original, target):
            raise DesktopError("文件落点或身份未核实。")
        self.view.expected[folder, name] = target
        if verb == "move":
            del self.view.expected["", name]
        if not self.verify()["intact"]:
            raise DesktopError("文件操作后检测到额外变化。")


@contextmanager
def fixture(conflict=False):
    """只在显式进入上下文后启动专用资源管理器，退出由同一夹具负责。"""
    view = _View(conflict)
    for parent in reversed(view.path.parents):
        _plain(parent)
    with view:
        yield Shelf(view)
