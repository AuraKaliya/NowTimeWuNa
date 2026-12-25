"""Exercise the Windows launcher and one-instance behavior in a clean session."""

from tests.support.paths import PROJECT_ROOT
import os
import subprocess
import time
from pathlib import Path

import win32con
import win32gui
import win32process

root = PROJECT_ROOT
lock = root / "build/tmp/nowtime.lock"


def wait_for(condition, seconds=12):
    finish = time.monotonic() + seconds
    while time.monotonic() < finish:
        result = condition()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("timed out waiting for the NowTime window or lock")


def own(title, pid):
    windows = []

    def visit(hwnd, _):
        if (
            win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and win32gui.GetWindowText(hwnd) == title
            and win32gui.IsWindowVisible(hwnd)
        ):
            windows.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    return windows


def main():
    """仅显式运行时启动、核验并关闭专用实例。"""
    os.chdir(root)
    if lock.exists():
        raise SystemExit("Exit your existing NowTime instance first.")
    launcher = subprocess.Popen([str(root / "NowTime.exe")])
    wait_for(lock.exists)
    pid = int(lock.read_bytes().splitlines()[0])
    assert pid and pid != os.getpid()
    pet = wait_for(lambda: own("NowTime · Live2D", pid))[0]
    panel = wait_for(lambda: own("NowTime · 对话", pid))[0]
    try:
        assert launcher.wait(8) == 0
        print("PASS .exe + pythonw windows")
        win32gui.PostMessage(panel, win32con.WM_CLOSE, 0, 0)
        wait_for(lambda: not win32gui.IsWindowVisible(panel))
        second = subprocess.run([str(root / "NowTime.exe")], timeout=8)
        assert second.returncode == 0
        wait_for(lambda: win32gui.IsWindowVisible(panel))
        assert len(own("NowTime · Live2D", pid)) == 1
        assert int(lock.read_bytes().splitlines()[0]) == pid
        print("PASS single instance and reopen")
    finally:
        if pet in own("NowTime · Live2D", pid):
            win32gui.PostMessage(pet, win32con.WM_CLOSE, 0, 0)
        wait_for(lambda: not lock.exists() and not win32gui.IsWindow(pet))
        print("PASS instance exit")


if __name__ == "__main__":
    main()
