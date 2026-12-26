"""主桌面显式选择的单文件工作副本。模型和工作进程均不能指定交付路径。"""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
from unicodedata import category
from uuid import uuid4

import pywintypes
import win32con as con
import win32file as fs
import winerror

from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS


_ACTIVE = frozenset("""
    .exe .com .scr .dll .sys .cpl .ocx .pif .lnk .url .scf .library-ms .search-ms .reg .inf
    .msi .msp .mst .appx .msix .appinstaller .application .vhd .vhdx .iso .hta .chm .msc .jar
    .bat .cmd .ps1 .psm1 .psd1 .wsf .wsh .js .jse .vbs .vbe .py .pyw .sh .bash .rb .php
    .docm .xlsm .xlam .dotm .pptm .ppam .sldm .potm .html .htm .xhtml
""".split())
_UNSAFE = (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_DEVICE | con.FILE_ATTRIBUTE_OFFLINE
           | con.FILE_ATTRIBUTE_VIRTUAL | con.FILE_ATTRIBUTE_ENCRYPTED)
_BYTES = 1024 * 1024


@dataclass(frozen=True)
class _Version:
    """名称和时间戳不能单独证明是同一份文件。"""

    identity: tuple
    modified: tuple
    size: int
    digest: bytes


@dataclass(frozen=True)
class WorkCopy:
    """原件路径只在主控内存中保留，允许软件保存时重建副本文件。"""

    task_id: str
    source: Path
    path: Path
    _folder: tuple
    _original: _Version


@dataclass(frozen=True)
class Revision:
    """用户选择另存位置之前冻结的副本修订。"""

    task_id: str
    _version: _Version
    changed: bool

    @property
    def size(self):
        """按实际保存的文件字节数展示。"""
        return self._version.size


def _check(stop):
    """取消或切换到工作进程均不能提交文件。"""
    if PATHS.work_session is not None:
        raise DesktopError("请在主桌面选择工作文件和交付位置。")
    if stop is not None and stop.is_set():
        raise DesktopError("已取消文件操作，未交付。")


@contextmanager
def _handles(stop):
    """同次检查固定路径和文件句柄，错误不向界面或报告回显真实路径。"""
    _check(stop)
    try:
        with ExitStack() as stack:
            yield stack
    except (OSError, pywintypes.error, ValueError, TypeError, OverflowError):
        raise DesktopError("无法独占核实文件。请先保存并关闭文件，检查本地位置与权限。") from None


def _path(value, *, folder=False):
    """先从字面上拒绝远程和设备路径、备用数据流、保留名及重定向字符。"""
    raw = os.fspath(value)
    if (not isinstance(raw, str) or not re.match(r"^[a-zA-Z]:[/\\]", raw)
            or re.search(r'[:*?"<>|]', raw[2:]) or any(category(c) in ("Cc", "Cf", "Cs") for c in raw)
            or any(not part or part.endswith((" ", ".")) or Path(part).is_reserved()
                   for part in re.split(r"[/\\]", raw[3:]))):
        raise DesktopError("请选择普通的本地绝对路径。")
    path = Path(raw)
    if fs.GetDriveType(path.anchor) != fs.DRIVE_FIXED:
        raise DesktopError("只支持本机固定磁盘上的文件。")
    if not folder and (not path.suffix or path.suffix.casefold() in _ACTIVE):
        raise DesktopError("请选择带扩展名的作品文件，不能使用程序、脚本或快捷方式。")
    return path


def _open(stack, path, *, folder=False, new=False):
    """逐级固定目录。现有文件独占只读，新文件独占创建且只对自己有清理权限。"""
    access = 0x80 if folder else fs.GENERIC_READ  # FILE_READ_ATTRIBUTES
    if new:
        access |= fs.GENERIC_WRITE | con.DELETE
    flags = fs.FILE_FLAG_OPEN_REPARSE_POINT
    if folder:
        flags |= fs.FILE_FLAG_BACKUP_SEMANTICS
    handle = fs.CreateFile(str(path), access, fs.FILE_SHARE_READ | fs.FILE_SHARE_WRITE if folder else 0,
                           None, fs.CREATE_NEW if new else fs.OPEN_EXISTING, flags, None)
    stack.callback(handle.Close)
    return handle


def _identity(handle, path, *, folder=False):
    """核对实际打开对象与路径、类型、磁盘身份。拒绝链接与需保留额外数据流的文件。"""
    attrs, creation, _, _, volume, _, _, links, hi, lo = fs.GetFileInformationByHandle(handle)
    actual = fs.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\")
    if (fs.GetFileType(handle) != fs.FILE_TYPE_DISK or Path(actual) != path or not (hi or lo)
            or attrs & _UNSAFE or bool(attrs & con.FILE_ATTRIBUTE_DIRECTORY) != folder):
        raise DesktopError("文件或目录身份不明确，不能通过重解析点或外部位置操作。")
    if not folder:
        if links != 1 or attrs & (con.FILE_ATTRIBUTE_HIDDEN | con.FILE_ATTRIBUTE_SYSTEM):
            raise DesktopError("只能处理单一普通文件，不能使用硬链接、系统或隐藏文件。")
        streams = fs.GetFileInformationByHandleEx(handle, fs.FileStreamInfo)
        if [s["StreamName"] for s in streams] != ["::$DATA"]:
            raise DesktopError("文件包含额外数据流，无法完整保留来源标记或其他内容。")
    return volume, hi, lo, creation


def _pin(stack, folder, *, create=False):
    """祖先目录均保留句柄直到任务退出，创建副本目录时不复用其它任务的目录。"""
    for part in (*reversed(folder.parents), folder):
        if create and part != Path(folder.anchor):
            try:
                part.mkdir()
            except FileExistsError:
                pass
        identity = _identity(_open(stack, part, folder=True), part, folder=True)
    return identity


def _header(handle):
    """按当前句柄检查首部。用户重命名文件不会绕过常见程序和脚本检查。"""
    fs.SetFilePointer(handle, 0, fs.FILE_BEGIN)
    status, head = fs.ReadFile(handle, 2)
    if status or head in (b"MZ", b"#!"):
        raise DesktopError("文件内容可能是可执行程序或脚本。")


def _version(handle, path, stop, *, output=None):
    """按块从已固定句柄读取摘要，输出时同步复制；首部和读完后的元数据均需验证。"""
    _check(stop)
    identity = _identity(handle, path)
    _header(handle)
    before = fs.GetFileInformationByHandleEx(handle, fs.FileBasicInfo)
    size = fs.GetFileSize(handle)
    fs.SetFilePointer(handle, 0, fs.FILE_BEGIN)
    digest = sha256()
    read = 0
    while read < size:
        _check(stop)
        status, data = fs.ReadFile(handle, min(size-read, _BYTES))
        if status or not data:
            raise DesktopError("文件读取不完整，已停止。")
        digest.update(data)
        read += len(data)
        if output is not None and fs.WriteFile(output, data) != (0, len(data)):
            raise DesktopError("文件写入不完整，未交付。")
    after = fs.GetFileInformationByHandleEx(handle, fs.FileBasicInfo)
    times = ("LastWriteTime", "ChangeTime")
    if (read != fs.GetFileSize(handle) or any(before[k] != after[k] for k in times)
            or identity != _identity(handle, path)):
        raise DesktopError("核验过程中发现文件变化，请重新检查。")
    _check(stop)
    return _Version(identity, tuple(after[k] for k in times), size, digest.digest())


def _publish(source, path, destination, stop, *, expected=None, register=None):
    """同目录临时句柄写完并重读，再用不覆盖的原子重命名发布。失败只清理本次新建对象。"""
    stage = destination.with_name(f".{uuid4().hex}.part")
    with ExitStack() as stack:
        _check(stop)
        output = _open(stack, stage, new=True)
        try:
            version = _version(source, path, stop, output=output)
            if expected is not None and version != expected:
                raise DesktopError("工作副本在确认后已改变，请重新核实再另存。")
            fs.FlushFileBuffers(output)
            saved = _version(output, stage, stop)
            if version.digest != saved.digest or version.size != saved.size:
                raise DesktopError("另存文件与工作副本不一致，未交付。")
            if register is not None:
                register(version)
            _check(stop)
            try:
                fs.SetFileInformationByHandle(output, fs.FileRenameInfo,
                                              dict(ReplaceIfExists=False, RootDirectory=None, FileName=str(destination)))
            except pywintypes.error:
                raise DesktopError("不能发布到该位置，请选择未占用的新文件名。") from None
            if _identity(output, destination) != saved.identity:
                raise DesktopError("无法证实另存位置，已停止。")
            return version
        except BaseException:
            fs.SetFileInformationByHandle(output, fs.FileDispositionInfo, True)
            raise


def work_folder():
    """仅给主控文件选择器提供起始目录，不扫描已有工作文件。"""
    _check(None)
    return PATHS.data / "workspace-copies"


def _read_token(handle, path):
    """本机校验记录只有固定长度的随机密钥或摘要，任何内容都不能被解释为路径。"""
    _identity(handle, path)
    if fs.GetFileSize(handle) == 32:
        fs.SetFilePointer(handle, 0, fs.FILE_BEGIN)
        status, data = fs.ReadFile(handle, 32)
        if not status and len(data) == 32:
            return data
    raise DesktopError("工作副本校验记录损坏，已停止。")


def _write_token(handle, path, value):
    """独占新记录，落盘后回读校验，不覆盖已有凭据。"""
    _identity(handle, path)
    if fs.WriteFile(handle, value) != (0, 32):
        raise DesktopError("无法保存工作副本校验记录。")
    fs.FlushFileBuffers(handle)
    if not hmac.compare_digest(_read_token(handle, path), value):
        raise DesktopError("无法核实工作副本校验记录。")


def _receipts(stack, *, create=False):
    """主控本地校验目录与任务目录分离，恢复时绝不生成替代密钥。"""
    folder = _path(PATHS.data / "workspace-receipts", folder=True)
    _pin(stack, folder, create=create)
    path = folder / ".key"
    try:
        key = _open(stack, path)
    except pywintypes.error as exc:
        if not create or exc.winerror != winerror.ERROR_FILE_NOT_FOUND:
            raise
        key = _open(stack, path, new=True)
        try:
            _write_token(key, path, os.urandom(32))
        except BaseException:
            fs.SetFileInformationByHandle(key, fs.FileDispositionInfo, True)
            raise
    return folder, _read_token(key, path)


def _binding(copy, key):
    """绑定两个用户选择、任务目录和原件基线。磁盘上只写摘要，不写原件路径或内容。"""
    version = copy._original
    data = ("workspace-copy-v1", copy.task_id, str(copy.source), str(copy.path), copy._folder,
            version.identity, version.modified, version.size, version.digest.hex())
    encoded = json.dumps(data, default=lambda stamp: stamp.astimezone(timezone.utc).isoformat()).encode()
    return hmac.digest(key, encoded, "sha256")


def prepare(source, *, root=None, stop=None):
    """将所选已保存文件复制到全新任务目录。不打开软件，不将路径交给模型。"""
    with _handles(stop) as stack:
        original = _path(source)
        folder = _path(root if root is not None else work_folder(), folder=True)
        if original.is_relative_to(folder):
            raise DesktopError("请从工作副本目录以外选择原件。")
        _pin(stack, original.parent)
        chosen = _open(stack, original)
        _identity(chosen, original)
        _check(stop)
        _header(chosen)
        _pin(stack, folder, create=True)
        task = uuid4().hex
        parent = folder / task
        parent.mkdir()
        identity = _identity(_open(stack, parent, folder=True), parent, folder=True)
        output = parent / original.name
        records, key = _receipts(stack, create=True)
        path = records / task
        record = _open(stack, path, new=True)

        def register(version):
            """副本对外可见之前，先保存与本次实际复制版本一致的校验记录。"""
            copy = WorkCopy(task, original, output, identity, version)
            _write_token(record, path, _binding(copy, key))

        try:
            version = _publish(chosen, original, output, stop, register=register)
        except BaseException:
            fs.SetFileInformationByHandle(record, fs.FileDispositionInfo, True)
            raise
        return WorkCopy(task, original, output, identity, version)


def recover(source, path, *, root=None, stop=None):
    """只核实用户重新选中的两份文件。恢复任务不恢复旧的另存确认。"""
    with _handles(stop) as stack:
        original, current = _path(source), _path(path)
        folder = _path(root if root is not None else work_folder(), folder=True)
        task = current.parent.name
        if (original.is_relative_to(folder) or current.parent.parent != folder
                or not re.fullmatch("[0-9a-f]{32}", task) or original.name != current.name):
            raise DesktopError("请选择任务目录中的工作副本和同名原件。")
        try:
            records, key = _receipts(stack)
            record = records / task
            expected = _read_token(_open(stack, record), record)
        except (OSError, pywintypes.error):
            raise DesktopError("无法取得原始校验记录，不能恢复此副本。") from None
        identity = _pin(stack, current.parent)
        _pin(stack, original.parent)
        version = _version(_open(stack, original), original, stop)
        copy = WorkCopy(task, original, current, identity, version)
        if not hmac.compare_digest(expected, _binding(copy, key)):
            raise DesktopError("原件、任务位置或版本与创建时不符，请保留双方文件并核对。")
        _version(_open(stack, current), current, stop)
        return copy


def _current(stack, copy, stop):
    """主件替换或原地修改均阻止交付。用户的数据和工作区中的产物都保留。"""
    if (type(copy) is not WorkCopy or copy.path.parent.name != copy.task_id
            or copy.path.name != copy.source.name):
        raise DesktopError("工作副本的任务身份不匹配。")
    _pin(stack, _path(copy.source).parent)
    if _version(_open(stack, copy.source), copy.source, stop) != copy._original:
        raise DesktopError("原件已被修改或替换，请保留两份文件并核对差异。")
    if _pin(stack, _path(copy.path).parent) != copy._folder:
        raise DesktopError("工作副本目录已被替换，已停止。")
    return _open(stack, copy.path)


def inspect(copy, *, stop=None):
    """取得用户即将核对的独立修订。另存为时必须再次绑定这份修订。"""
    with _handles(stop) as stack:
        current = _current(stack, copy, stop)
        version = _version(current, copy.path, stop)
        return Revision(copy.task_id, version, version.digest != copy._original.digest)


def deliver(copy, revision, destination, *, stop=None):
    """只发布已核实且用户明确选择保留的变化，绝不覆盖源文件、已有结果或其它副本。"""
    with _handles(stop) as stack:
        current = _current(stack, copy, stop)
        if type(revision) is not Revision or revision.task_id != copy.task_id:
            raise DesktopError("请重新检查本次任务的工作副本。")
        if not revision.changed or revision._version.digest == copy._original.digest:
            raise DesktopError("工作副本内容尚未改变，没有需要交付的修改。")
        path = _path(destination)
        if path.suffix.casefold() != copy.path.suffix.casefold() or path.is_relative_to(copy.path.parent.parent):
            raise DesktopError("请选择工作副本目录外的新文件名，并保留原扩展名。")
        _pin(stack, path.parent)
        _publish(current, copy.path, path, stop, expected=revision._version)
        return path
