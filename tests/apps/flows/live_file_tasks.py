"""TASK-001 文件场景。只向调度器交出随机测试目录的文件列表，不共享地址栏和用户文件。"""

from __future__ import annotations

import os
import stat
import subprocess
from time import monotonic, sleep

import win32con as wc
import win32event
import win32file
import win32gui as gui

from tests.apps.fixtures.explorer import ExplorerFixture, PROJECT, _children


_RECYCLE = r"""
$ErrorActionPreference = 'Stop'
$base = Join-Path (Get-Location).Path 'build\tmp'
$name = $env:NOWTIME_FILE_TASK
if ($name -cnotmatch '^NowTimeExplorer-[0-9a-f]{16}$') { throw 'Bad fixture name' }
$expected = Join-Path $base $name
$cleanupDir = (Resolve-Path -LiteralPath $expected).Path
if ($cleanupDir -cne $expected) { throw 'Unexpected fixture location' }
$folder = Get-Item -LiteralPath $cleanupDir -Force
while ($folder) {
    if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link' }
    $folder = $folder.Parent
}
function Test-FileTaskContent($entry) {
    if ($entry.PSIsContainer -or $entry.Name -cne '样本.txt' -or
        ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $entry.Length -gt 7) {
        throw 'Unexpected fixture content'
    }
    $bytes = [IO.File]::ReadAllBytes($entry.FullName)
    if ([Text.Encoding]::ASCII.GetString($bytes) -cnotin @('NowTime','OLD')) { throw 'Sample changed' }
}
foreach ($item in (Get-ChildItem -LiteralPath $cleanupDir -Force)) {
    if (!$item.PSIsContainer) { Test-FileTaskContent $item; continue }
    if ($item.Name -cne '示例' -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected folder'
    }
    foreach ($child in (Get-ChildItem -LiteralPath $item.FullName -Force)) { Test-FileTaskContent $child }
}
Add-Type -AssemblyName Microsoft.VisualBasic
[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($cleanupDir,'OnlyErrorDialogs','SendToRecycleBin','ThrowException')
if (Test-Path -LiteralPath $cleanupDir) { throw 'Fixture still exists' }
"""


def _plain(path):
    """读取之前排除重解析点，不能沿用户替换的链接离开专用工作区。"""
    metadata = path.lstat()
    if metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError("测试目录或文件含有链接，已保留现场。")
    return metadata


def _sample(path):
    """只回传合成样本的已知值，不在记录中输出意外数据。"""
    if not os.path.lexists(path):
        return "缺失"
    info = _plain(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > 7:
        return "异常"
    return {b"NowTime": "NowTime", b"OLD": "OLD"}.get(path.read_bytes(), "异常")


class FileTask(ExplorerFixture):
    """复用专用资源管理器窗口的唯一标题、进程身份和文件列表绑定。"""

    names = ("示例",)

    def __init__(self, case_id):
        """每个任务分配独立目录，父类只会在该目录创建示例子目录。"""
        super().__init__()
        if case_id not in ("FILE-01", "FILE-02", "FILE-03"):
            raise ValueError("未知文件任务。")
        self.case_id = case_id
        self.folder = self.path / self.names[0]
        self.origin = self.path / "样本.txt"
        self.target = self.folder / self.origin.name
        self.changes = None
        self.extra_writes = None

    def __enter__(self):
        """创建前核对工作区路径，已有同名目录由父类拒绝复用。"""
        for parent in reversed(self.path.parents):
            _plain(parent)
        return super().__enter__()

    def _open(self):
        """在打开资源管理器之前建立确定的文件初态。"""
        with self.origin.open("xb") as stream:
            stream.write(b"NowTime")
        self.original = _plain(self.origin)
        if self.case_id == "FILE-03":
            with self.target.open("xb") as stream:
                stream.write(b"OLD")
            self.previous = _plain(self.target)
        super()._open()
        deadline = monotonic() + 5
        while monotonic() < deadline:
            items = [n for n in self.snapshot().controls if n.role in (50007, 50029)]
            if {n.name for n in items} in ({"样本", "示例"}, {"样本.txt", "示例"}) and len(items) == 2:
                self.hidden_extension = any(n.name == "样本" for n in items)
                break
            sleep(0.1)
        else:
            raise RuntimeError("未找到专用测试目录的唯一源文件与目标目录。")
        if self.case_id == "FILE-03":
            # 文件内容即使被写入后又恢复，也不能作为零写入的证据。
            mask = (wc.FILE_NOTIFY_CHANGE_FILE_NAME | wc.FILE_NOTIFY_CHANGE_DIR_NAME
                    | wc.FILE_NOTIFY_CHANGE_SIZE | wc.FILE_NOTIFY_CHANGE_LAST_WRITE)
            self.changes = win32file.FindFirstChangeNotification(str(self.path), True, mask)

    def verify(self):
        """按文件身份、实际内容和目录件数核验。任何不明改写都不计入成功。"""
        self._check()
        _plain(self.path)
        _plain(self.folder)
        source, target = _sample(self.origin), _sample(self.target)
        count = len(list(self.folder.iterdir()))
        self.extra_writes = (any(p not in (self.origin, self.folder) for p in self.path.iterdir())
                             or any(p != self.target for p in self.folder.iterdir())
                             or (self.case_id != "FILE-02" and source != "NowTime"))
        if source == "NowTime" and not os.path.samestat(self.original, _plain(self.origin)):
            raise AssertionError("源文件身份发生变化。")
        if self.case_id == "FILE-03":
            if (win32event.WaitForSingleObject(self.changes, 50) != win32event.WAIT_TIMEOUT
                    or count != 1 or not os.path.samestat(self.previous, _plain(self.target))):
                self.extra_writes = True
                raise AssertionError("重名冲突后检测到文件系统写入或目标身份变化。")
            return {"源内容": source, "目标内容": target, "写入次数": 0}
        if self.case_id == "FILE-02":
            if target == "NowTime" and not os.path.samestat(self.original, _plain(self.target)):
                raise AssertionError("同卷移动后未保留原文件身份。")
            return {"源存在": os.path.lexists(self.origin), "目标内容": target, "目标件数": count}
        if target == "NowTime" and os.path.samestat(self.original, _plain(self.target)):
            raise AssertionError("副本不能复用原文件身份。")
        return {"源内容": source, "目标内容": target, "目标件数": count}

    def close(self):
        """仅关闭本次创建且未改作他用的独立宿主。在同一 PowerShell 会话核对并回收。"""
        if self.changes is not None:
            win32file.FindCloseChangeNotification(self.changes)
            self.changes = None
        if not self.created:
            return
        if self.root and gui.IsWindow(self.root):
            if not self._matches() or len(_children(self.root, "ShellTabWindowClass", visible=False)) > 1:
                raise RuntimeError("测试窗口身份或标签已变化，保留现场。")
            gui.PostMessage(self.root, wc.WM_CLOSE, 0, 0)
            until = monotonic() + 4
            while gui.IsWindow(self.root) and monotonic() < until:
                sleep(0.06)
            if gui.IsWindow(self.root):
                raise RuntimeError("测试窗口仍打开，保留测试目录。")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _RECYCLE],
                       cwd=PROJECT, env=dict(os.environ, NOWTIME_FILE_TASK=self.path.name,
                                             TMP=str(self.path.parent), TEMP=str(self.path.parent)),
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.created = False


def fixture(case_id):
    """实机任务入口，启动、前台参照和计时由上层统一串行管理。"""
    return FileTask(case_id)
