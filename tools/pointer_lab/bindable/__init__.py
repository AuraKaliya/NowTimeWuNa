"""只读检查已授权离屏窗口中的位置绑定。仅独立专项加载，常规测试不需要 SDK。"""

import ctypes
from hashlib import file_digest
import os
from pathlib import Path
import sys

from PySide6 import QtCore
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickWindow
from shiboken6 import getCppPointer, isValid


_FOLDER = Path(__file__).resolve().parent
_BUILD = _FOLDER.parents[2] / "build" / "pointer-lab-bindable"
_MODULES = {
    "Core": "2ddd0de52a60683fb8ae000e81755334a2892eb75e3b7a720a5cf721e6539835",
    "Gui": "a03a55835fc415136c6853b3606dbf2bfb54869deffefb7b9529a2c56a8ca62e",
    "Qml": "957b99622ba20133757d44bc5d290afc2b0170cac7783aa65436fd1f77844cbf",
    "Quick": "7817eefa478ee1372fabe60a59de433fb24b225f4227db7d46894a9835928e56",
}
_SDK = (
    "95ccbfe3792f6d6fb9503c37e8fa53fc4ba06db97c025327bb5b3b8c28b69c2e",
    "949ff451ec061af17d71392658eede6bd7fbddcc26eab95e833cda76493718c3",
    "0acef9905ea3724d815ed43fac2a3f87413779e9430a7fef64a4e0e996d96966",
    "4f47c97bf2b3abee7b1db630cccf9eed7993d0614480bb79b88f0e34e7ef229f",
)
_REQUIRED = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                 QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")


def _digest(path):
    """只比较项目实际构建和当前运行时，不跟随路径重定向。"""
    if path.resolve(strict=True) != path:
        raise RuntimeError("实验组件目录发生重定向")
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _runtime():
    """要求当前进程装载的四个运行库都来自已核验的同版 PySide6。"""
    kernel = ctypes.WinDLL("kernel32")
    module = kernel.GetModuleHandleW
    module.argtypes, module.restype = (ctypes.c_wchar_p,), ctypes.c_void_p
    path = kernel.GetModuleFileNameW
    path.argtypes, path.restype = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32), ctypes.c_uint32
    for part, expected in _MODULES.items():
        name = f"Qt6{part}.dll"
        handle = module(name)
        buf = ctypes.create_unicode_buffer(32768)
        if not handle or not 0 < path(handle, buf, len(buf)) < len(buf):
            raise RuntimeError(f"无法确认已加载的 {name}")
        if Path(buf.value) != Path(QtCore.__file__).parent / name or _digest(Path(buf.value)) != expected:
            raise RuntimeError(f"运行时与对照版本不一致 {name}")


def load():
    """限自建应用创建窗口前显式启用。核验当前平台、工具链、代码、库和关键头文件。"""
    app = QGuiApplication.instance()
    if (sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8 or QtCore.qVersion() != "6.12.1"
            or not isinstance(app, QGuiApplication) or app.thread() != QtCore.QThread.currentThread()
            or app.platformName() != "offscreen" or app.allWindows()
            or any(os.environ.get(k) != v for k, v in _REQUIRED.items())):
        raise RuntimeError("需要在专用 Qt 6.12.1 离屏应用创建窗口前调用")
    _runtime()
    binary = _BUILD / "position_bindings.dll"
    files = (binary, _FOLDER / "bindings.cpp", _FOLDER / "Build.ps1")
    try:
        recorded = (_BUILD / "validated.txt").read_text("ascii").split()
        expected = [*map(_digest, files), *_SDK]
    except OSError as exc:
        raise RuntimeError("请先构建独立的位置绑定实验组件") from exc
    if recorded != expected:
        raise RuntimeError("实验组件与当前源码或 QtBase SDK 不一致")
    query = ctypes.PyDLL(str(binary)).lab_position_bindings
    query.argtypes, query.restype = (ctypes.c_size_t,), ctypes.c_int

    def read(target):
        """返回当前属性的绑定位。没有证据返回 None，两个 False 也不能证明没有布局约束。"""
        if (not isValid(app) or app.thread() != QtCore.QThread.currentThread()
                or not isinstance(target, QQuickItem) or not isValid(target)
                or target.thread() != app.thread() or target.signalsBlocked()):
            return None
        window = app.focusWindow()
        if not isinstance(window, QQuickWindow) or target.window() is not window:
            return None
        flags = query(getCppPointer(target)[0])
        if flags not in range(4):
            return None
        return bool(flags & 1), bool(flags & 2)

    return read
