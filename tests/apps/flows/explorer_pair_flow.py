"""将合成样本从一个专用资源管理器窗口移入另一个窗口中的测试文件夹。"""

from tests.apps.fixtures.explorer import ExplorerFixture
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import win32api
import win32gui as gui

from nowtime.adapters.windows import foreground as desktop, workspace
from nowtime.adapters.apps.explorer import files as explorer_files, file_tasks
from nowtime.application.conversation import turns

DATA = b"NowTime paired Windows fixture"


def idle():
    """测试之前等待桌面空闲。"""
    deadline = monotonic() + 45
    while ((win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF) < 2000:
        if monotonic() > deadline:
            raise RuntimeError("尚未空闲，未打开窗口。")
        sleep(0.25)


def snapshot(first, second):
    """在两个选定的文件视图内重新取样，不读取窗口外的画面。"""
    from dataclasses import replace

    start = monotonic()
    source = replace(first.source(), peers=(second.source(),))
    return workspace.combine(source, [first.snapshot(), second.snapshot()], start)


def verify():
    """通过两个全局编号指定源和目标，核对内容、同名目录与鼠标位置。"""
    idle()
    with ExplorerFixture() as left, ExplorerFixture() as right:
        origin = left.path / "跨窗示例"
        target = right.path / right.names[1] / origin.name
        origin.write_bytes(DATA)
        try:
            deadline = monotonic() + 12
            while monotonic() < deadline:
                group = snapshot(left, right)
                source = [
                    i for i, n in enumerate(group.controls, 1)
                    if n.name == origin.name and n.role in file_tasks.ITEMS and group.owners[i - 1][0] == 0
                ]
                dest = [
                    i for i, n in enumerate(group.controls, 1)
                    if n.name == right.names[1] and n.role in file_tasks.ITEMS and group.owners[i - 1][0] == 1
                ]
                if len(source) == len(dest) == 1:
                    break
                sleep(0.15)
            else:
                raise AssertionError("未发现专用窗口中的测试项目。")
            plan = turns.proposal(group, {"type": "move", "id": source[0], "to_id": dest[0]}, autonomous=True)
            current = file_tasks.rebind(plan, snapshot(left, right))
            before = gui.GetCursorPos()
            front = gui.GetForegroundWindow()
            with (
                patch.object(desktop, "_send", side_effect=AssertionError("input")),
                patch.object(win32api, "SetCursorPos", side_effect=AssertionError("cursor")),
                patch.object(gui, "SetForegroundWindow", side_effect=AssertionError("focus")),
                ThreadPoolExecutor(max_workers=1) as worker,
            ):
                result = worker.submit(explorer_files.execute, current, Event()).result(timeout=15)
            assert "已核对" in result and not origin.exists() and target.read_bytes() == DATA
            assert not (left.path / left.names[1] / origin.name).exists()
            print("PASS two real Explorer views, matching names, verified destination and source")
            print("Cursor unchanged", before == gui.GetCursorPos(), "foreground unchanged", front == gui.GetForegroundWindow())
        finally:
            for path, root in ((origin, left.path), (target, right.path)):
                if path.exists() and path.resolve().is_relative_to(root.resolve()) and path.read_bytes() == DATA:
                    path.unlink()


if __name__ == "__main__":
    verify()
