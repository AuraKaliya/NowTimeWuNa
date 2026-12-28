"""专用空白写字板。独立回读已授权样本，正文不保存到磁盘。"""

import ctypes
import os
from pathlib import Path
import re
import subprocess
from threading import Event
from time import monotonic, sleep

import win32api
import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows.document import RichDocument
from nowtime.core.observation import DesktopError
from tests.desktop.fixtures.task_host import Host, Idle, Sentinel, TMP


def _windows(pid):
    """只筛选本次 Popen 进程的可见无归属窗口，不读取其他窗口标题。"""
    result = []

    def collect(hwnd, _):
        """共享进程、子窗口和弹窗不能充当测试主窗。"""
        if (win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and gui.IsWindowVisible(hwnd) and not gui.GetWindow(hwnd, wc.GW_OWNER)):
            result.append(hwnd)
        return True

    gui.EnumWindows(collect, None)
    return result


def _read(edit, msg, wp=0, lp=0):
    """通过独立的有界查询核对真实正文与选区。"""
    ok, result = gui.SendMessageTimeout(edit, msg, wp, lp, wc.SMTO_ABORTIFHUNG | wc.SMTO_BLOCK | 0x20, 500)
    if not ok:
        raise RuntimeError("无法读取专用文档。")
    return result


class Journal:
    """专用进程、原始空文档和本轮写入的合成值共同构成授权边界。"""

    def __init__(self):
        """启动前不探查其他文档和写字板实例。"""
        self.proc = self.doc = None
        self.hwnd = self.pid = 0
        self.startup_activated = False
        self.lines = []
        self.selected = ""

    def __enter__(self):
        """用独立写字板进程新建空文档，不传文件名、不请求激活。"""
        self.idle = Idle()
        exe = Path(os.environ["ProgramFiles"]) / "Windows NT/Accessories/wordpad.exe"
        if not exe.is_file():
            raise FileNotFoundError("此系统没有安装写字板。")
        TMP.mkdir(exist_ok=True, parents=True)
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "USERPROFILE",
                                  "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "HOMEDRIVE", "HOMEPATH", "PATH"}}
        env.update(TEMP=str(TMP), TMP=str(TMP))
        info = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW,
                                      wShowWindow=wc.SW_SHOWNOACTIVATE)
        self.idle.check()
        self.proc = subprocess.Popen([str(exe)], cwd=TMP, env=env, startupinfo=info, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.pid = self.proc.pid
        until = monotonic() + 12
        error = None
        while monotonic() < until and self.proc.poll() is None:
            windows = _windows(self.pid)
            self.startup_activated |= gui.GetForegroundWindow() in windows
            if len(windows) == 1 and gui.GetClassName(windows[0]).casefold() == "wordpadclass":
                self.hwnd = windows[0]
                try:
                    self.doc = RichDocument(self.hwnd, self.pid)
                    self.validate()
                    return self
                except (DesktopError, gui.error) as exc:
                    error = exc
            sleep(.08)
        raise RuntimeError("未确认写字板初态，保留现场。") from error

    def _identity(self):
        """始终核对 Popen 存活、进程身份、唯一主窗和未保存的标题。"""
        self._check_input()
        if (not self.proc or not self.doc or self.proc.poll() is not None or self.proc.pid != self.pid
                or self.doc.hwnd != self.hwnd or _windows(self.pid) != [self.hwnd]):
            raise RuntimeError("专用写字板实例已变化。")
        self.doc.check_identity()

    def _check_input(self):
        """用户介入即停止，退出清理也不得再处理该文档。"""
        if win32api.GetLastInputInfo() != self.idle.last:
            raise RuntimeError("检测到用户活动，保留专用文档。")

    def validate(self):
        """应用和受控文本任一改变就中断。"""
        self._identity()
        self.doc.validate()
        if self.verify()["extra"]:
            raise RuntimeError("专用文档出现其他内容或选区。")

    def observe(self):
        """仅公开已经写入且经独立回读确认的合成值。"""
        self.validate()
        return {"actions": [{"id": "append", "label": "在文档末尾追加一行（value），不可重复"},
                            {"id": "select", "label": "选中文档中已有的整行（value）"}],
                "lines": self.lines.copy(), "selected": self.selected}

    def perform(self, action, value, stop):
        """不接受文件路径、命令或多行输入，文本来源另由上层校验。"""
        if (action not in ("append", "select") or type(value) is not str or not 1 <= len(value) <= 60
                or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9_-]+(?:\.txt)?", value)):
            raise DesktopError("写字板只接受单行测试值。")
        self.validate()
        self.doc.perform(action, value, stop)
        if action == "append":
            self.lines.append(value)
            self.selected = ""
        else:
            self.selected = value
        self.validate()

    def verify(self):
        """从真实控件取样并同授权写入记录核对，未知内容仅记异常，不返回正文。"""
        self._identity()
        edit = self.doc.edit
        buf = ctypes.create_unicode_buffer(4097)
        length = _read(edit, wc.WM_GETTEXT, len(buf), ctypes.addressof(buf))
        pair = _read(edit, wc.EM_GETSEL)
        text = buf.value.replace("\r\n", "\n").replace("\r", "\n")
        start, end = pair & 65535, (pair >> 16) & 65535
        expected = "\n".join(self.lines)
        pos = len(expected)
        if self.selected:
            pos = sum(len(line) + 1 for line in self.lines[:self.lines.index(self.selected)])
        if (not 0 <= length < 4096 or length != len(buf.value) or text != expected
                or (start, end) != (pos, pos + len(self.selected))):
            return {"lines": [], "selected": "", "extra": True}
        return {"lines": text.splitlines(), "selected": text[start:end], "extra": False}

    def __exit__(self, *_):
        """只结束本次创建且保持已知状态的未保存专用进程，不触发保存对话框。"""
        if self.proc.poll() is None:
            self.validate()
            self._check_input()
            self.proc.terminate()
            self.proc.wait(timeout=5)


def fixture():
    """构造一项独立的写字板任务。"""
    return Journal()


def smoke():
    """仅在获准实测时使用。先核对独立前台编辑，再验证追加、选择和追加后的选区。"""
    idle, stop = Idle(), Event()
    with Host("reference") as ref, fixture() as port:
        ref.focus(idle)
        probe = Sentinel(ref, True, idle, stop.set)
        probe.targets = (port.hwnd,)
        with probe.monitor():
            for action, value in (("append", "回归"), ("append", "样本.txt"), ("select", "回归"),
                                  ("append", "AB-29"), ("select", "样本.txt")):
                probe.guard()
                port.perform(action, value, stop)
                print(action, len(port.lines), flush=True)
                sleep(.08)
            data = port.verify()
        if (data != {"lines": ["回归", "样本.txt", "AB-29"], "selected": "样本.txt", "extra": False}
                or any(probe.flags().values())):
            raise RuntimeError("写字板初测未通过。")
        print("实测通过", "启动时激活", port.startup_activated, "参照字符", probe.sent, probe.flags())


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    if parser.parse_args().smoke:
        smoke()
