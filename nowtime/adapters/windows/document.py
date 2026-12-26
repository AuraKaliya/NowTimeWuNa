"""对已授权的新建 RichEdit 文档逐行追加和选择。只用子控件消息，不激活应用。"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import background, foreground, input_focus, window_tree
from nowtime.core.observation import DesktopError, Takeover


_LIMIT = 4096
_CLASSES = {"richedit20w", "richedit50w", "richedit60w"}


def _editor(hwnd, pid):
    """只接受原进程唯一、可见、可写的 Unicode 多行编辑区。"""
    hits = []

    def collect(child, _):
        """同一窗口的工具栏、搜索框与其它进程宿主均不能替代正文。"""
        if (gui.GetClassName(child).casefold() in _CLASSES and gui.IsWindowVisible(child)
                and gui.GetWindowLong(child, wc.GWL_STYLE) & wc.ES_MULTILINE):
            hits.append(child)
        return True

    gui.EnumChildWindows(hwnd, collect, None)
    if len(hits) != 1:
        raise DesktopError("没有找到唯一的专用文档编辑区。")
    edit = hits[0]
    style = gui.GetWindowLong(edit, wc.GWL_STYLE)
    if (not gui.IsChild(hwnd, edit) or win32process.GetWindowThreadProcessId(edit)[1] != pid
            or not gui.IsWindowEnabled(edit) or not style & wc.ES_MULTILINE
            or style & (wc.ES_PASSWORD | wc.ES_READONLY)):
        raise DesktopError("编辑区不允许后台追加。")
    return edit


def _units(text):
    """RichEdit 选区以 UTF-16 码元计数，段落换行计一个位置。"""
    return len(text.encode("utf-16-le")) // 2


@dataclass(frozen=True)
class _State:
    text: str = ""
    start: int = 0
    end: int = 0


class RichDocument:
    """持有首次绑定的空文档与最近一次已核实的内容，任何外部变化都暂停写入。"""

    def __init__(self, hwnd, pid):
        """只允许从空文档开始。既有文字不进入本轮操作上下文。"""
        self.hwnd, self.pid = hwnd, pid
        self.birth, _ = window_tree.process(pid)
        owner, self.title = foreground._target(hwnd)
        if owner != pid or not self.title or foreground.foreground_root(hwnd) != hwnd:
            raise DesktopError("无法确认文档窗口身份。")
        self.edit = _editor(hwnd, pid)
        self.state = _State()
        self.validate()
        if background._message(self.edit, wc.EM_GETMODIFY, 0, 0):
            raise Takeover("此文档已有修改。")

    def check_identity(self):
        """句柄、进程启动时间、标题、可见性及唯一编辑区每次必须一致。"""
        pid, title = foreground._target(self.hwnd)
        if (pid != self.pid or window_tree.process(pid)[0] != self.birth
                or not foreground.same_title(self.title, title)
                or not gui.IsWindowEnabled(self.hwnd) or _editor(self.hwnd, pid) != self.edit):
            raise Takeover("文档或编辑区已改变。")

    def _read(self):
        """有界回读，不对外传递未经核实的现有内容。"""
        self.check_identity()
        data = ctypes.create_unicode_buffer(_LIMIT + 1)
        size = background._message(self.edit, wc.WM_GETTEXT, len(data), ctypes.addressof(data))
        if not 0 <= size < _LIMIT or size != _units(data.value):
            raise DesktopError("无法完整核实文档内容。")
        text = data.value.replace("\r\n", "\n").replace("\r", "\n")
        pair = background._message(self.edit, wc.EM_GETSEL, 0, 0)
        return _State(text, pair & 65535, (pair >> 16) & 65535)

    def validate(self):
        """同长度替换、插入符移动和选区变化也属于接管。"""
        if self._read() != self.state:
            raise Takeover("文档内容或选区已改变，已保留现场。")

    def _write(self, state, msg, wp, lp, stop):
        """每个写边界重新核对，收到中断或读数异常后不补发。"""
        self.validate()
        input_focus.require_background(self.hwnd)
        foreground.begin_input(stop)
        background._message(self.edit, msg, wp, lp)
        if self._read() != state:
            raise DesktopError("未能确认编辑结果，已停止。")
        self.state = state

    def perform(self, action, value, stop):
        """追加一行或选中唯一完整行。控件句柄和选区坐标均由本地确定。"""
        if (action not in ("append", "select") or type(value) is not str or not value
                or not value.isprintable() or _units(value) > 256):
            raise DesktopError("请指定一行普通文字。")
        foreground._checkpoint(stop)
        if not foreground._actions.acquire(blocking=False):
            raise DesktopError("上一动作尚未结束。")
        try:
            before = input_focus.require_background(self.hwnd)
            try:
                self._apply(action, value, stop)
            finally:
                input_focus.verify(before, input_focus.current(), self.hwnd)
        finally:
            foreground._actions.release()

    def _apply(self, action, value, stop):
        """追加前必要时先收起旧选区，明确回读末尾的空选区，永不替换原文字。"""
        self.validate()
        text = self.state.text
        lines = text.splitlines()
        if action == "select":
            if lines.count(value) != 1:
                raise DesktopError("未找到唯一的指定行。")
            start = sum(_units(row) + 1 for row in lines[:lines.index(value)])
            end = start + _units(value)
            target = _State(text, start, end)
            if target == self.state:
                raise DesktopError("目标行已经选中。")
            self._write(target, wc.EM_SETSEL, start, end, stop)
            return
        if value in lines:
            raise DesktopError("文档已有相同行，不重复追加。")
        suffix = ("\n" if text else "") + value
        end = _units(text + suffix)
        if end + len(lines) >= _LIMIT:
            raise DesktopError("文档达到本轮追加上限。")
        pos = _units(text)
        if (self.state.start, self.state.end) != (pos, pos):
            self._write(_State(text, pos, pos), wc.EM_SETSEL, pos, pos, stop)
        data = ctypes.create_unicode_buffer(suffix.replace("\n", "\r"))
        self._write(_State(text + suffix, end, end), wc.EM_REPLACESEL, 1, ctypes.addressof(data), stop)
