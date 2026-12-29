"""TASK-001 的隔离 Blender 进程。只准备专用场景和独立终态检查，用户指令经产品入口执行。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import shutil
import stat
import subprocess
from time import monotonic, sleep

import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground, watch


PROJECT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parents[1] / "fixtures" / "blender_tasks.py"
CASES = ("BLEND-01", "BLEND-02", "BLEND-03", "BLEND-04", "COOP-05")


def _asks_which(reply):
    """核对实际二选一问句，单独的拒绝、操作说明和完成声明均不算澄清。"""
    obj = r"(?:旋转|转动)(?:选中的?)?(?:物体|立方体)"
    view = r"(?:换个|更换|切换|改变|调整|旋转)视角"
    choice = rf"(?:{obj}[，,]?还是{view}|{view}[，,]?还是{obj})"
    hint = r"(?:转动物体请指定轴和角度(?:，例如“把选中的立方体绕Z轴旋转45度”)?。)?"
    return isinstance(reply, str) and bool(re.fullmatch(
        rf"(?:你想|你是想|您想)?{choice}[？?]{hint}", "".join(reply.split())))


def _belongs(pid, hwnd):
    """只检查已由当前进程启动的窗口，拒绝同名进程和所属弹窗。"""
    return (gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.IsWindowVisible(hwnd) and not gui.GetWindow(hwnd, 4)
            and gui.GetClassName(hwnd) == "GHOST_WindowClass")


def _window(child):
    """等待测试 PID 下唯一的已就绪主窗，不从任意 Blender 标题推断身份。"""
    until = monotonic() + 8
    while monotonic() < until and child.poll() is None:
        windows = []

        def collect(hwnd, _):
            """不查询其它应用的标题或内容。"""
            try:
                if _belongs(child.pid, hwnd):
                    windows.append(hwnd)
            except gui.error:
                pass
            return True

        gui.EnumWindows(collect, None)
        if len(windows) == 1:
            return windows[0]
        sleep(0.05)
    raise RuntimeError("未找到测试进程唯一的 Blender 主窗口")


class BlenderTask:
    """跨多个用例复用一份出厂场景，按编号隔离观察结果。"""

    def __init__(self, child, folder):
        """只有父进程持有的专用子进程可成为测试目标。"""
        self.child = child
        self.folder = folder
        self.index = 0
        self.case = None
        self.hwnd = None
        self.failed = False
        self.extra_writes = None

    def connect(self):
        """确认启动凭据及版本，先于任何共享或授权操作。"""
        ready = self._read(60)
        if ready["pid"] != self.child.pid or not ready["version"].startswith("5."):
            raise RuntimeError("测试 Blender 进程与版本不符")
        self.version = ready["version"]
        self.hwnd = _window(self.child)

    def _read(self, timeout):
        """只读取当前编号的数值，不记录外部进程或窗口文本。"""
        path = self.folder / f"out-{self.index}.json"
        until = monotonic() + timeout
        while monotonic() < until:
            if path.exists():
                data = json.loads(path.read_text("ascii"))
                if "error" in data:
                    raise RuntimeError(f"Blender 专用场景错误 {data['error']} {data['frames']}")
                return data
            if self.child.poll() is not None:
                raise RuntimeError(f"Blender 测试子进程异常退出 {self.child.returncode}")
            sleep(0.01)
        raise TimeoutError("未取得专用场景响应")

    def _send(self, command):
        """只向本轮测试进程的独立目录传递固定测试消息。"""
        if self.failed:
            raise RuntimeError("测试场景已失联")
        # 任一环节未确认均保留现场，不能补发退出或在其它用例中重用。
        self.failed = True
        if self.child.poll() is not None or not _belongs(self.child.pid, self.hwnd):
            raise RuntimeError("测试窗口身份已变化")
        self.index += 1
        packet = dict(command=command, hwnd=self.hwnd, until=monotonic() + 4)
        path = self.folder / "in.tmp"
        path.write_text(json.dumps(packet), encoding="ascii")
        path.replace(self.folder / f"in-{self.index}.json")
        result = self._read(6)
        self.failed = False
        return result

    def source(self):
        """按真实窗口身份取得只读控件源，插件能力由 Watch 自行发现。"""
        if not self.case or self.child.poll() is not None or not _belongs(self.child.pid, self.hwnd):
            self.failed = True
            raise RuntimeError("测试实例未就绪")
        self._send("check")
        pid, title = foreground._target(self.hwnd)
        if pid != self.child.pid:
            self.failed = True
            raise RuntimeError("窗口进程不符")
        return watch.Source(self.hwnd, title, pid, vision=False)

    @contextmanager
    def prepare(self, case_id):
        """每项单独建立授权，不把上一项的许可、选择或结果传给下一项。"""
        if case_id not in (*CASES, "FEATURES") or self.case:
            raise ValueError("未知或重叠的 Blender 用例")
        self.extra_writes = None
        self._send(case_id)
        self.case = case_id
        try:
            yield self
        finally:
            self.case = None
            if not self.failed:
                self._send("off")

    def switch_selection(self):
        """在预告后、提交前依据测试脚本改选第二个独立网格。"""
        if self.case != "COOP-05":
            raise ValueError("此用例禁止改变用户选区")
        self._send("switch")

    def verify(self, reply=""):
        """场景判断取自独立数值读回。澄清问题另核对产品实际答复。"""
        if not self.case:
            raise RuntimeError("未准备测试场景")
        data = self._send("verify")
        values = data["values"]
        self.extra_writes = data["extra"]
        if self.case == "BLEND-02":
            values["区分视角与物体"] = _asks_which(reply)
        return values

    def close(self):
        """场景身份由 Blender 主线程复核。失联、未完成握手或退出超时均禁止强制结束。"""
        if not self.hwnd or self.case or self.failed or self.child.poll() is not None:
            return False
        return self._send("quit") == {"safe": True} and self.child.wait(8) == 0


def _recycle(folder):
    """在同一个 PowerShell 会话复核独立目录和所有路径后移到回收站。"""
    command = r"""
$ErrorActionPreference = 'Stop'
$name = $env:NOWTIME_BLEND_CLEANUP
if ($name -cnotmatch '^blend-task-[a-f0-9]{16}$') { throw 'Bad name' }
$root = Join-Path (Get-Location).Path 'build\tmp'
$expected = Join-Path $root $name
$cleanupDir = (Resolve-Path -LiteralPath $expected).Path
if ($cleanupDir -cne $expected) { throw 'Unexpected directory' }
$dir = Get-Item -LiteralPath $cleanupDir -Force
while ($dir) {
    if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link' }
    $dir = $dir.Parent
}
function Test-BlenderContent($dir, $top) {
    foreach ($file in Get-ChildItem -LiteralPath $dir -Force) {
        if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link' }
        if ($top -and $file.Name -cnotmatch '^(resources|temp|in\.tmp|out\.tmp|(in|out)-\d+\.json)$') {
            throw 'Unrecognized fixture content'
        }
        if ($file.PSIsContainer) { Test-BlenderContent $file.FullName $false }
    }
}
Test-BlenderContent $cleanupDir $true
Add-Type -AssemblyName Microsoft.VisualBasic
[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($cleanupDir,'OnlyErrorDialogs','SendToRecycleBin','ThrowException')
if (Test-Path -LiteralPath $cleanupDir) { throw 'Fixture still present' }
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                   cwd=PROJECT, env=dict(os.environ, NOWTIME_BLEND_CLEANUP=folder.name),
                   check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)


@contextmanager
def batch():
    """明确启动测试时才创建 Blender 空白实例。用户的原有实例不参与测试。"""
    exe = shutil.which("blender")
    if not exe:
        raise RuntimeError("需要已安装的 Blender 5.x")
    folder = PROJECT / "build" / "tmp" / ("blend-task-" + token_hex(8))
    for parent in reversed(folder.parents):
        if parent.exists() and parent.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("测试工作区包含重解析点")
    folder.mkdir(parents=True)
    recycle = True
    try:
        temp = folder / "temp"
        temp.mkdir()
        resources = folder / "resources"
        for name in ("config", "scripts", "datafiles"):
            (resources / name).mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "PYTHON"))
               and not k.upper().endswith(("_API_KEY", "_SECRET", "_TOKEN"))}
        env.update(NOWTIME_BLENDER_FIXTURE=str(folder), TEMP=str(temp), TMP=str(temp),
                   BLENDER_USER_RESOURCES=str(resources), BLENDER_USER_CONFIG=str(resources / "config"),
                   BLENDER_USER_SCRIPTS=str(resources / "scripts"), BLENDER_USER_DATAFILES=str(resources / "datafiles"))
        child = subprocess.Popen([exe, "--factory-startup", "--disable-autoexec", "--offline-mode",
                                  "--no-window-focus", "--window-geometry", "40", "40", "920", "580",
                                  "--python-exit-code", "1", "--python", str(SCRIPT)],
                                 cwd=temp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        recycle = False
        task = BlenderTask(child, folder)
        try:
            task.connect()
            yield task.prepare
        finally:
            recycle = task.close()
    finally:
        if not recycle:
            raise RuntimeError(f"无法确认 Blender 测试场景安全退出，已停止并保留现场 {folder.name}")
        _recycle(folder)


@contextmanager
def fixture(case_id):
    """单项复测使用新实例。批量任务优先使用 batch。"""
    if case_id not in (*CASES, "FEATURES"):
        raise ValueError("未知 Blender 用例")
    with batch() as run, run(case_id) as task:
        yield task
