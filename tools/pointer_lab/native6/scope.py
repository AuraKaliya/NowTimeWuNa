"""研究用 Qt 6.12.1 状态作用域。只在本项目、已匹配版本的离屏进程内加载。"""

import ctypes as c
from hashlib import file_digest
import os
from pathlib import Path
import sys

from PySide6 import QtCore
from PySide6.QtWidgets import QApplication
from shiboken6 import getCppPointer


_FOLDER = Path(__file__).resolve().parent
_TARGET = _FOLDER.parents[2] / "build" / "pointer-lab-qt6"
# Windows MSVC 2022 x64 PySide6 Essentials 6.12.1，代码和数据节已和对应官方 QtBase 比较。
_RUNTIME = {
    "Core": "2ddd0de52a60683fb8ae000e81755334a2892eb75e3b7a720a5cf721e6539835",
    "Gui": "a03a55835fc415136c6853b3606dbf2bfb54869deffefb7b9529a2c56a8ca62e",
    "Widgets": "2cc6d2221d25d95c2571baabf6afbf7f014f2831e38939f1a206883db264ac76",
}
_SDK = (
    "47fdf789c75edb757f963f8c7799ee54c8f42707cf83b1ce2a078e81d0c289dc",
    "0acef9905ea3724d815ed43fac2a3f87413779e9430a7fef64a4e0e996d96966",
    "4f47c97bf2b3abee7b1db630cccf9eed7993d0614480bb79b88f0e34e7ef229f",
    "1c5c5fb23ebcd6f3cc0dcb3aab042bcf74882f5b581f7cd1ca712c84a5ddcae1",
)
_CALLBACK = c.CFUNCTYPE(c.c_int)


def _digest(file):
    """拒绝重解析和路径重定向。"""
    if file.resolve(strict=True) != file:
        raise RuntimeError("实验组件位置不符")
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _runtime():
    """核查本进程实际装载的 Qt 动态库，不能只检查包版本或相邻文件。"""
    if (sys.platform != "win32" or c.sizeof(c.c_void_p) != 8 or QtCore.qVersion() != "6.12.1"
            or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or not QApplication.instance()
            or QApplication.platformName() != "offscreen"):
        raise RuntimeError("需要专用的离屏 Windows x64 进程和 Qt 6.12.1")
    kernel = c.WinDLL("kernel32")
    kernel.GetModuleHandleW.argtypes, kernel.GetModuleHandleW.restype = (c.c_wchar_p,), c.c_void_p
    kernel.GetModuleFileNameW.argtypes = (c.c_void_p, c.c_wchar_p, c.c_uint32)
    for name, expected in _RUNTIME.items():
        module = f"Qt6{name}.dll"
        handle = kernel.GetModuleHandleW(module)
        out = c.create_unicode_buffer(32768)
        if not handle or not 0 < kernel.GetModuleFileNameW(handle, out, len(out)) < len(out):
            raise RuntimeError(f"无法核实 {module}")
        if (Path(out.value) != Path(QtCore.__file__).parent / module or _digest(Path(out.value)) != expected):
            raise RuntimeError(f"实际 Qt 组件与验证环境不一致 {module}")


def load():
    """要求显式构建及源码、头文件与库版本校验。不能降级到其它版本。"""
    _runtime()
    binary = _TARGET / "scene_scope.dll"
    files = (binary, _FOLDER / "bridge.cpp", _FOLDER.parent / "qt_scope.h", _FOLDER / "Build.ps1")
    recorded = (_TARGET / "validated.txt").read_text(encoding="ascii").split()
    if recorded != [*map(_digest, files), *_SDK]:
        raise RuntimeError("需用匹配的 SDK 重新构建实验组件")
    lib = c.CDLL(str(binary))
    for name, args in (("start", [c.c_size_t]), ("count", [c.c_int]), ("cancel", [c.c_int]),
                       ("call", [c.c_int, _CALLBACK]), ("finish", [])):
        func = getattr(lib, "lab_" + name)
        func.argtypes, func.restype = args, c.c_int
    return lib


class Tables:
    """两个局部设备与一份原始场景状态。每个实验独立登记与核销。"""

    def __init__(self, lib, scene):
        self.lib = lib
        if not lib.lab_start(getCppPointer(scene)[0]):
            raise RuntimeError("实验要求独占一张自有空闲画布")

    def counts(self):
        """读取共享表和两份工具表，禁止在切换过程中读出不完整的快照。"""
        return tuple(self.lib.lab_count(i) for i in range(3))

    def run(self, slot, dispatch):
        """回调期间由栈对象隔离。出错也必须先恢复，然后在 Python 侧重新抛出。"""
        errors = []

        @_CALLBACK
        def deliver():
            """异常不得穿过 C 调用边界。"""
            try:
                dispatch()
                return 1
            except BaseException as exc:
                errors.append(exc)
                return 0

        status = self.lib.lab_call(slot, deliver)
        if errors:
            raise errors[0]
        if not status:
            raise RuntimeError("不允许虚拟手势重入或场景已失效")

    def cancel(self, slot):
        """只删除已经撤销的本地手势，不向其它设备发布释放。"""
        if not self.lib.lab_cancel(slot):
            raise RuntimeError("仍在派发中，不能清除工具状态")

    def close(self):
        """析构时不接管或更改真实用户状态。"""
        if not self.lib.lab_finish():
            raise RuntimeError("工作期未结束")
