"""资源管理器文件任务。用 Shell 视图定位，用系统返回值和文件身份核对结果。"""

from __future__ import annotations

from nowtime.adapters.windows import controls as uia
from nowtime.core.observation import Takeover
import ctypes
import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import win32api
import win32con as wc
import win32gui as gui

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import displays, input_focus, monitors
from nowtime.adapters.apps.explorer import controls as explorer_controls
from nowtime.adapters.apps.explorer.identity import NamedFile, SourceIdentity, endpoints

_CHANGED = "资源管理器的位置、标签或文件已改变，请重新核对。"
_CONFLICT = "目标中已有同名项目，未覆盖。请指定其他目录或先处理重名。"
_UNKNOWN = "移动已经提交，暂时无法确认文件落点，请核对两边目录。没有重复移动。"
_dangerous = ctypes.WinDLL("shlwapi").AssocIsDangerous
_dangerous.argtypes = [ctypes.c_wchar_p]
_dangerous.restype = ctypes.c_int


@dataclass
class Entry:
    """仅在本次操作的 STA 线程内持有 Shell 对象。"""

    window: object
    browser: object
    pane: int
    folder: Path
    path: Path
    control: d.Control
    snap: d.Snapshot
    identity: os.stat_result

    def check(self, api, stop):
        """提交前复核标签、工作目录、控件及文件身份。"""
        d._checkpoint(stop)
        s = self.snap
        if (
            self.browser.QueryActiveShellView().GetWindow() != self.pane
            or Path(self.window.Document.Folder.Self.Path) != self.folder
            or d._target(s.hwnd) != (s.pid, s.title)
            or d._rect(s.hwnd) != s.rect
            or not os.path.samestat(self.identity, self.path.stat())
        ):
            raise d.DesktopError(_CHANGED)
        root = api.ElementFromHandle(self.pane)
        if not explorer_controls.safe_view(s, root):
            raise d.DesktopError(_CHANGED)
        controlled = uia.find(root, api, s, self.control, stop, file_view=True)
        if self.control.selected is not None:
            selection = uia.pattern(controlled, "SelectionItem")
            if not selection or bool(selection.CurrentIsSelected) != self.control.selected:
                raise d.DesktopError("选中项目已改变，已取消本步。")
        d._checkpoint(stop)


def _entry(api, win, control, stop, *, ordinary=False):
    """由已授权的文件列表反查活动标签，不接受外部路径、窗口句柄或命令。"""
    import pythoncom
    from win32com.client import dynamic
    from win32com.shell import shell

    if not explorer_controls.explorer(win):
        raise d.DesktopError("请指定资源管理器文件列表中的项目。")
    owner = d.foreground_root(win.hwnd)
    windows = dynamic.Dispatch("Shell.Application").Windows()
    for i in range(windows.Count):
        d._checkpoint(stop)
        try:
            window = windows.Item(i)
            if not window or int(window.HWND) != owner:
                continue
            provider = window._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
            browser = provider.QueryService(shell.SID_STopLevelBrowser, shell.IID_IShellBrowser)
            pane = browser.QueryActiveShellView().GetWindow()
            if not d.within(win.hwnd, pane) or not gui.IsWindowVisible(pane):
                continue
            root = api.ElementFromHandle(pane)
            if not explorer_controls.safe_view(win, root):
                continue
        except (pythoncom.com_error, AttributeError, gui.error, OSError):
            continue
        folder = window.Document.Folder
        parent = Path(folder.Self.Path)
        if not parent.is_absolute() or not parent.is_dir():
            raise d.DesktopError("请打开文件实际所在的目录。")
        # 文件扩展名隐藏时，显示名必须能唯一映射到实际项目。
        item = folder.ParseName(control.name)
        if not item or item.Name != control.name or Path(item.Path).name != control.name:
            items = folder.Items()
            candidates = []
            for j in range(items.Count):
                d._checkpoint(stop)
                candidate = items.Item(j)
                if candidate and candidate.Name == control.name:
                    candidates.append(candidate)
                    if len(candidates) > 1:
                        break
            if len(candidates) != 1:
                raise d.DesktopError("无法唯一定位文件，请显示扩展名或指定完整名称。")
            item = candidates[0]
        path = Path(item.Path)
        if not item.IsFileSystem or path.parent != parent or not path.is_absolute():
            raise d.DesktopError(_CHANGED)
        entry = Entry(window, browser, pane, parent, path, control, win, path.lstat() if ordinary else path.stat())
        entry.check(api, stop)
        return entry
    raise d.DesktopError("无法核对当前标签，请在资源管理器文件列表中指定项目。")


def _source_id(entry, info):
    """只传递文件或实际目录的稳定标识，不保留 Shell 对象或文件内容。"""
    if (not info.st_ino or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise d.DesktopError("无法确认文件身份，请核对完整文件名。")
    return SourceIdentity(entry.pane, str(entry.path), info.st_dev, info.st_ino,
                                     info.st_size, info.st_mtime_ns)


def confirm_source(win, control, requested):
    """只读核对用户原话中的源名称。请求文字只用于比对，不能用来拼接或打开路径。"""
    with explorer_controls.apartment(win), d._session() as api:
        entry = _entry(api, win, control, None, ordinary=True)
        if entry.path.name != requested or (control.name != requested and not stat.S_ISREG(entry.identity.st_mode)):
            raise d.DesktopError("显示名称对应的实际文件名与要求不符，请核对完整文件名。")
        return _source_id(entry, entry.identity)


def _digest(path, stop):
    """仅在跨卷复制时核对内容，读取过程中响应用户打断。"""
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            d._checkpoint(stop)
            result.update(chunk)
    return result.digest()


def _object(path, iid):
    """从本机已核实的项目取得 Shell 数据对象或拖放目标。"""
    from win32com.shell import shell

    pidl = shell.SHParseDisplayName(str(path), 0)[0]
    parent = shell.SHGetDesktopFolder().BindToObject(pidl[:-1], None, shell.IID_IShellFolder)
    return parent.GetUIObjectOf(0, [pidl[-1:]], iid, 0)[1]


def _notify_directories(*folders):
    """移动已经核实后通知 Shell 更新视图。通知失败不能触发第二次移动。"""
    from win32com.shell import shell, shellcon

    for folder in folders:
        try:
            shell.SHChangeNotify(
                shellcon.SHCNE_UPDATEDIR, shellcon.SHCNF_PATHW | shellcon.SHCNF_FLUSHNOWAIT,
                str(folder), None,
            )
        except (OSError, gui.error, TypeError):
            continue


def _drop(source, folder, point, stop, check):
    """通过文件夹拖放接口协商移动，将同一数据对象交给静默文件操作。"""
    import pythoncom
    from win32com.shell import shell, shellcon

    from nowtime.application.actions.pointer import progress

    data = _object(source, pythoncom.IID_IDataObject)
    target = _object(folder, pythoncom.IID_IDropTarget)
    keys, move = wc.MK_LBUTTON | wc.MK_SHIFT, 2
    # 明确演示时逐步展示虚拟指针轨迹，不占用系统鼠标。
    for step in range(21):
        progress(step / 20, True)
        d._checkpoint(stop, 0.025)
    effect = target.DragEnter(data, keys, point, move)
    try:
        if not effect & move or not target.DragOver(keys, point, move) & move:
            raise d.DesktopError("此文件夹未接受移动拖放，未发出放下操作。")
    finally:
        # 文件夹默认的 Drop 会激活进度窗口。先释放悬停反馈，避免两个接口重复提交。
        target.DragLeave()

    operation = pythoncom.CoCreateInstance(
        shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation
    )
    operation.SetOperationFlags(
        shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | shellcon.FOFX_EARLYFAILURE
        | shellcon.FOF_NO_CONNECTED_ELEMENTS
    )
    destination = shell.SHCreateItemFromParsingName(str(folder), None, shell.IID_IShellItem)
    operation.MoveItems(data, destination)
    check()
    d._checkpoint(stop)
    progress(1, False)
    try:
        d.begin_input(stop)
        operation.PerformOperations()
        if operation.GetAnyOperationsAborted():
            raise d.DesktopError(_UNKNOWN)
    except pythoncom.com_error as exc:
        raise d.DesktopError(_UNKNOWN) from exc


def move(source, folder, stop, check, *, drop_point=None):
    """无覆盖移动单个项目，分别核实原位置、目标身份或跨卷内容。"""
    d._checkpoint(stop)
    if not folder.is_dir():
        raise d.DesktopError("没有找到指定的目标文件夹，请核对目录名称或让它出现在共享视图中。")
    source_info, folder_info = source.stat(), folder.stat()
    target = folder / source.name
    if source.parent.samefile(folder):
        raise d.DesktopError("该项目已经在目标文件夹中。")
    if source.is_dir() and folder.resolve().is_relative_to(source.resolve()):
        raise d.DesktopError("不能把文件夹移入它自己或它的子目录。")
    if os.path.lexists(target):
        raise d.DesktopError(_CONFLICT)
    cross = source_info.st_dev != folder_info.st_dev
    if cross and not stat.S_ISREG(source_info.st_mode):
        raise d.DesktopError("跨卷文件夹需要逐项核对，尚未移动。")
    digest = _digest(source, stop) if cross else None

    def ready():
        """提交前最后一次确认源、目标目录和同名冲突。"""
        check()
        if not os.path.samestat(folder_info, folder.stat()) or not os.path.samestat(source_info, source.stat()):
            raise d.DesktopError(_CHANGED)
        if os.path.lexists(target):
            raise d.DesktopError(_CONFLICT)
        d._checkpoint(stop)

    ready()
    try:
        if drop_point is not None:
            _drop(source, folder, drop_point, stop, ready)
        else:
            # 不使用 REPLACE_EXISTING。跨卷由 Windows 完成复制与源项移除。
            d.begin_input(stop)
            win32api.MoveFileEx(str(source), str(target), 0x02 | 0x08)
    except (OSError, gui.error) as exc:
        if getattr(exc, "winerror", None) in (80, 183):
            raise d.DesktopError(_CONFLICT) from exc
        if getattr(exc, "winerror", None) in (5, 32, 33):
            raise d.DesktopError("文件正被占用或目录拒绝访问，请检查文件和权限。") from exc
        raise d.DesktopError(_UNKNOWN) from exc

    deadline = monotonic() + 3
    while monotonic() < deadline:
        if not os.path.lexists(source) and target.exists():
            if not os.path.samestat(folder_info, folder.stat()):
                break
            if (not cross and os.path.samestat(source_info, target.stat())) or (
                cross and target.stat().st_size == source_info.st_size and _digest(target, stop) == digest
            ):
                _notify_directories(source.parent, folder)
                return "已核对，项目已移入目标文件夹，原位置已移出。"
            break
        d._checkpoint(stop, 0.08)
    raise d.DesktopError(_UNKNOWN)


def duplicate_or_rename(source, target, stop, check, *, rename=False):
    """仅操作单个普通文件，不经过剪贴板、不覆盖，核对原件、结果与父目录。"""
    folder = target.parent
    original, parent = source.lstat(), folder.lstat()
    if (not stat.S_ISREG(original.st_mode) or not stat.S_ISDIR(parent.st_mode)
            or (original.st_file_attributes | parent.st_file_attributes) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise d.DesktopError("只支持普通文件与实际目录。")
    if rename and (source.parent != folder or source.suffix.casefold() != target.suffix.casefold()):
        raise d.DesktopError("重命名请保留原扩展名和所在目录。")
    if os.path.lexists(target):
        raise d.DesktopError(_CONFLICT)
    digest = None if rename else _digest(source, stop)
    check()
    current = source.lstat()
    if (not os.path.samestat(parent, folder.lstat()) or not os.path.samestat(original, current)
            or original.st_mtime_ns != current.st_mtime_ns or current.st_size != original.st_size
            or (not rename and _digest(source, stop) != digest)):
        raise d.DesktopError(_CHANGED)
    if os.path.lexists(target):
        raise d.DesktopError(_CONFLICT)
    d._checkpoint(stop)
    check()
    if not os.path.samestat(parent, folder.lstat()) or not os.path.samestat(original, source.lstat()):
        raise d.DesktopError(_CHANGED)
    d._checkpoint(stop)
    try:
        d.begin_input(stop)
        if rename:
            win32api.MoveFileEx(str(source), str(target), 0x08)
        else:
            win32api.CopyFile(str(source), str(target), True)
        d._checkpoint(stop)
        if not os.path.samestat(parent, folder.lstat()):
            raise d.DesktopError(_CHANGED)
        if rename:
            if not os.path.lexists(source) and os.path.samestat(original, target.lstat()):
                _notify_directories(folder)
                return "已核对，同一文件已更名。"
        elif (os.path.samestat(original, source.lstat()) and not source.samefile(target)
              and stat.S_ISREG(target.lstat().st_mode)
              and _digest(target, stop) == digest == _digest(source, stop)):
            _notify_directories(folder)
            return "已核对，副本内容与原件一致，原件保留。"
    except (OSError, gui.error) as exc:
        if getattr(exc, "winerror", None) in (80, 183):
            raise d.DesktopError(_CONFLICT) from exc
        raise d.DesktopError("未能核实文件变更，请检查文件占用和目标目录。") from exc
    raise d.DesktopError("文件状态发生变化，尚未核实结果。")


def _open(entry, stop):
    """只在原标签导航真实目录。文档关联应用可能无视显示参数，不能在后台启动。"""
    path = entry.path
    d._checkpoint(stop)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        if _dangerous(path.suffix):
            raise d.DesktopError("Windows 将此类型标为潜在危险项目，请在资源管理器中确认打开。")
        raise d.DesktopError("关联应用可能抢占前台，未打开文档。请先手动打开，再共享该窗口。")
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not os.path.samestat(info, entry.identity):
        raise d.DesktopError("目录身份不明或为链接，未打开。")
    owner = d.foreground_root(entry.snap.hwnd)
    input_focus.require_background(owner)
    d.begin_input(stop)
    entry.window.Navigate2(str(path))
    deadline = monotonic() + 5
    while monotonic() < deadline:
        d._checkpoint(stop, 0.08)
        input_focus.require_background(owner)
        try:
            if (int(entry.window.HWND) == owner and Path(entry.window.Document.Folder.Self.Path) == path
                    and not entry.window.Busy and os.path.samestat(info, path.lstat())):
                return "已核对，资源管理器已打开指定文件夹。"
        except (AttributeError, OSError):
            continue
    raise d.DesktopError("已请求打开目录，尚未核实当前视图。没有重复打开。")


def execute(plan, stop, *, with_evidence=False):
    """在一个 STA 工作线程内完成绑定、操作和结果核对，不传递 COM 对象给界面。"""
    snap, action = plan.snapshot, plan.action
    d.describe(snap, action)
    pairs = endpoints(snap, action)
    if ("folder" in action or action["type"] == "rename") and not plan.direct:
        raise d.DesktopError("请使用当前画面中的目标文件夹编号。")
    if not d._actions.acquire(blocking=False):
        raise d.DesktopError("上一动作尚未结束。")
    try:
        with explorer_controls.apartment(pairs[0][0]), d._session() as api:
            pinned = isinstance(plan, NamedFile)
            entries = [_entry(api, win, control, stop, ordinary=pinned and index == 0)
                       for index, (win, control) in enumerate(pairs)]
            source = entries[0]
            if pinned and _source_id(source, source.identity) != plan.identity:
                raise d.DesktopError(_CHANGED)

            def check():
                """两个窗口各自复查授权与实际控件，防止目标窗口中途变化。"""
                for entry in entries:
                    if isinstance(snap, displays.Screen):
                        if (
                            monitors.monitor(snap.monitor)[0] != snap.rect
                            or monitors.protected(api, entry.snap.hwnd)
                            or not d.within(entry.snap.hwnd, gui.WindowFromPoint(entry.control.center))
                        ):
                            raise d.DesktopError("文件项目被遮挡或显示器已改变。")
                    entry.check(api, stop)
                if pinned and _source_id(source, source.path.lstat()) != plan.identity:
                    raise d.DesktopError(_CHANGED)
                if snap.activity:
                    for entry in entries:
                        try:
                            input_focus.require_background(d.foreground_root(entry.snap.hwnd))
                        except Takeover as exc:
                            raise Takeover(str(exc), windows=((entry.snap.hwnd, entry.snap.pid),)) from exc

            if action["type"] == "open":
                check()
                message = _open(source, stop)
                return (message, True) if with_evidence else message
            if action["type"] == "rename":
                message = duplicate_or_rename(source.path, source.folder / action["name"], stop, check, rename=True)
                return (message, True) if with_evidence else message
            folder = entries[1].path if len(entries) == 2 else source.folder / action["folder"]
            if action["type"] == "copy":
                message = duplicate_or_rename(source.path, folder / source.path.name, stop, check)
                return (message, True) if with_evidence else message
            point = entries[1].control.center if plan.demonstrate else None
            message = move(source.path, folder, stop, check, drop_point=point)
            return (message, True) if with_evidence else message
    finally:
        d._actions.release()
