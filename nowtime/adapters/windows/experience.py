"""按软件版本隔离的视觉操作经验。只为当前现场提供线索，不授予动作权限。"""

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile

import pywintypes
import win32api
import win32event
import win32file
import win32process

from nowtime.adapters.windows import window, window_tree
from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS


# 只保存适配端口能独立确认的枚举。不得从窗口标题、OCR 或用户原话生成自由文本。
KINDS = frozenset("""
    inspect find tool item layer visibility menu panel node connect drag select scroll toggle
    crop brush eraser move zoom hand eyedropper pencil rectangle ellipse line
""".split())
KEYS = KINDS | frozenset("""
    top_left top top_right left center right bottom_left bottom bottom_right
    toolbar sidebar canvas list row layers port input output icon tab button checkbox eye
    file edit view image window tools settings help filter color shape text
    expand collapse click scroll_down scroll_up hide show
""".split())
_LIMIT = 65536
_ROWS = 128
_ERRORS = (pywintypes.error, OSError, ValueError, OverflowError, DesktopError)


def _program(pid):
    """仅读取已选窗口所属进程的本机映像路径，不查询命令行和文档。"""
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        buf = c.create_unicode_buffer(2048)
        size = w.DWORD(len(buf))
        if not window._query_path(int(handle), 0, buf, c.byref(size)):
            raise OSError
        path = Path(buf.value)
        if (not path.is_absolute() or len(path.drive) != 2
                or win32file.GetDriveType(path.anchor) != win32file.DRIVE_FIXED):
            raise OSError
        return path
    finally:
        handle.Close()


def _revision(path):
    """仅接受普通文件，同时识别程序被替换和就地升级。"""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or not info.st_ino or not info.st_size
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _binding(hwnd, expected, *, details=False):
    """前后核对进程出生时间。前半摘要区分安装，后半区分版本和被替换的程序文件。"""
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if expected is not None and expected != pid:
            return None
        owner = window_tree.process(pid)
        path = _program(pid)
        # 宿主执行不同文档或脚本时共享同一映像，不能据此区分软件。
        if path.stem.casefold() in {"python", "pythonw", "java", "javaw", "dotnet", "electron",
                                    "node", "applicationframehost", "wscript", "cscript"}:
            return None
        info = _revision(path)
        try:
            version = win32api.GetFileVersionInfo(str(path), "\\")
            numbers = (version["FileVersionMS"], version["FileVersionLS"])
        except pywintypes.error as exc:
            if exc.winerror not in (1812, 1813, 1814, 1815):
                raise
            numbers = ()  # 无版本资源的程序按文件身份、体积和更新时间区分。
        if (win32process.GetWindowThreadProcessId(hwnd)[1] != pid or window_tree.process(pid) != owner
                or info != _revision(path)):
            return None
        app = sha256(str(path).casefold().encode()).hexdigest()[:32]
        build = sha256(str(info + numbers).encode()).hexdigest()[:32]
        if details:
            version_pair = (numbers[0] >> 16, numbers[0] & 65535) if numbers else ()
            return owner, version_pair, app + build
        return pid, owner[0], app + build
    except (*_ERRORS, KeyError, TypeError):
        return None


def identify(snapshot):
    """只核实已授权窗口的软件来源。专用窗口不能因插件缺失而改用通用示范。"""
    from nowtime.core.observation import Software
    from nowtime.adapters.apps.browser.controls import is_browser
    from nowtime.adapters.apps.explorer.controls import explorer

    data = _binding(snapshot.hwnd, snapshot.pid, details=True)
    if not data:
        return None
    (birth, name), version, key = data
    try:
        generic = (not snapshot.capabilities and not is_browser(snapshot) and not explorer(snapshot)
                   and name.casefold() != "blender")
    except _ERRORS:
        return None
    return Software(name, version, key, (snapshot.hwnd, snapshot.pid, birth), generic)


def _valid(kind, keys):
    """整条经验都必须属于已知词表，避免把残缺的步骤当成已验证路径。"""
    return (type(kind) is str and kind in KINDS and type(keys) in (tuple, list)
            and 1 <= len(keys) <= 16 and all(type(k) is str and k in KEYS for k in keys))


@contextmanager
def _locked():
    """同一份用户数据的读改写串行化；锁超时只影响经验功能。"""
    file = PATHS.data / "visual-experience.json"
    name = sha256(str(file).casefold().encode()).hexdigest()
    mutex = win32event.CreateMutex(None, False, "Local\\NowTime.VisualExperience." + name)
    try:
        status = win32event.WaitForSingleObject(mutex, 800)
        if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TimeoutError
        try:
            yield file
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


def _load(file, *, rebuild=False):
    """仅在主动保存时重建截断的 JSON。读取和忘记不能把无法解析误报为空。"""
    try:
        info = file.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError
    with file.open("rb") as source:
        raw = source.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        if rebuild:
            return []
        raise ValueError from exc
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1
            or set(data) != {"version", "paths"} or not isinstance(data["paths"], list)):
        raise ValueError
    return [r for r in data["paths"][:_ROWS] if isinstance(r, list) and len(r) == 3
            and isinstance(r[0], str) and re.fullmatch("[a-f0-9]{64}", r[0]) and _valid(*r[1:])]


def _save(file, rows, owner, active):
    """同目录写完整后原子替换。失败仅清理本次临时文件，不改原件。"""
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=file.parent, prefix=".visual-", suffix=".tmp", delete=False)
    pending = Path(tmp.name)
    try:
        with tmp:
            raw = json.dumps({"version": 1, "paths": rows[:_ROWS]}, separators=(",", ":")).encode()
            if len(raw) > _LIMIT:
                raise ValueError
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        # 先核对耗时的窗口身份和程序版本，再检查请求是否仍有效。
        if not owner.available or not active():
            raise InterruptedError
        pending.replace(file)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


@dataclass(frozen=True, repr=False)
class Experience:
    """只有用户启用经验时才绑定。身份不明或存储不可用时返回空提示，不影响当前操作。"""

    _hwnd: int
    _owner: tuple | None

    @classmethod
    def for_window(cls, hwnd, *, pid=None):
        """由已授权的普通窗口建立本轮绑定，不创建文件。"""
        return cls(hwnd, _binding(hwnd, pid))

    @property
    def available(self):
        """判断绑定是否仍指向同一个进程和软件版本。"""
        return self._owner is not None and self._owner == _binding(self._hwnd, self._owner[0])

    def paths(self, kind):
        """返回最近三条已验证路径；使用者仍需以当前画面核对。"""
        if type(kind) is not str or kind not in KINDS:
            return []
        try:
            with _locked() as file:
                if self.available:
                    matches = [tuple(keys) for app, name, keys in _load(file)
                               if name == kind and app == self._owner[2]][:3]
                    if matches and self.available:
                        return matches
        except _ERRORS:
            pass
        return []

    def rank(self, kind, keys):
        """只提取当前候选与已验证经验的交集，不生成新候选。"""
        present = {k for k in keys if type(k) is str and k in KEYS}
        return list(dict.fromkeys(k for path in self.paths(kind) for k in path if k in present))

    def remember(self, kind, keys, *, active=lambda: True):
        """调用方完成业务核验后再保存整条路径，重复使用只更新顺序。"""
        if type(keys) not in (list, tuple) or len(keys) > 16:
            return False
        route = list(keys)
        if not _valid(kind, route):
            return False
        try:
            with _locked() as file:
                if not active() or not self.available:
                    return False
                app = self._owner[2]
                rows = [[app, kind, route]]
                count = 1
                for row in _load(file, rebuild=True):
                    if row[:2] == [app, kind]:
                        if count >= 3 or row[2] == route:
                            continue
                        count += 1
                    rows.append(row)
                _save(file, rows, self, active)
                return True
        except _ERRORS:
            return False

    def clear(self, *, active=lambda: True):
        """忘记当前安装的所有版本，其他软件的路径不受影响。"""
        try:
            with _locked() as file:
                if not active() or not self.available:
                    return False
                rows = _load(file)
                others = [row for row in rows if row[0][:32] != self._owner[2][:32]]
                if len(rows) != len(others):
                    _save(file, others, self, active)
                return True
        except _ERRORS:
            return False
