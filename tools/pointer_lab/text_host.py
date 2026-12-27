"""原生 Qt 文档的第二路编辑。限专用离屏控件，空闲时接入，原生历史按文档共享。"""

import os

from PySide6.QtCore import QEvent, QObject, QThread
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit
from shiboken6 import isValid


def _raw(text):
    """Qt 光标位置以 UTF-16 码元计，包含辅助平面字符时不能直接切 Python 字符串。"""
    return text.encode("utf-16-le")


def _span(cursor):
    """选区和零宽插入点均参与接管判定。"""
    return cursor.selectionStart(), cursor.selectionEnd()


class _TextTransactions(QObject):
    """持有宿主授予的第二光标。不改控件源码、焦点、可见用户光标或额外选区。"""

    def __init__(self, editor, linked=()):
        if (not QApplication.instance() or QApplication.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or not isinstance(editor, (QPlainTextEdit, QTextEdit))
                or QThread.currentThread() != editor.thread()):
            raise RuntimeError("只允许在自有离屏编辑器的界面线程接入")
        super().__init__(editor)
        self.editor, self.doc = editor, editor.document()
        self.views = (editor, *linked)
        if (len(set(self.views)) != len(self.views) or any(
                not isinstance(view, (QPlainTextEdit, QTextEdit)) or not isValid(view)
                or view.thread() != self.thread() or view.textCursor().document() is not self.doc for view in self.views)):
            raise ValueError("需要显式绑定同一文档的原生视图")
        self.registered = self.views
        self.pending = self.last = None
        self.busy = self.frozen = False
        self.revision = self.doc.revision()
        self.commands = 0
        self.doc.contentsChange.connect(self._changed)
        self.doc.undoCommandAdded.connect(self._added)
        for view in self.views:
            view.cursorPositionChanged.connect(self._take)
            view.selectionChanged.connect(self._take)
            view.installEventFilter(self)

    def eventFilter(self, watched, event):
        """视口隐藏或换父时取消准备，不能等到重新显示后继续写。"""
        if event.type() in (QEvent.Hide, QEvent.ParentChange):
            self.pending = self.last = None
        return False

    def _bound(self):
        """空闲时登记所有共享文档的控件。出现未绑定视图时不能推断其用户选择。"""
        return (all(isValid(view) and view.textCursor().document() is self.doc and not view.signalsBlocked()
                    and not view.textCursor().block().layout().preeditAreaText()
                    for view in self.registered) and not any(
                        isinstance(view, (QPlainTextEdit, QTextEdit)) and isValid(view) and view not in self.registered
                        and view.textCursor().document() is self.doc for view in QApplication.allWidgets()))

    def _owners(self, hi=-1, delta=0):
        """按 Qt 码元跟踪每个用户选区的两个端点和方向。"""
        result = []
        for view in self.views:
            cursor = view.textCursor()
            shift = delta if cursor.selectionStart() > hi else 0
            result.append((cursor.anchor() + shift, cursor.position() + shift, cursor.selectedText()))
        return result, QApplication.focusWidget()

    def _ready(self):
        """版本已递增但未收到内容通知时，可能仍处于宿主编辑块中。"""
        return (isValid(self) and QThread.currentThread() == self.thread() and not self.busy
                and not self.frozen and isValid(self.doc) and self.editor.textCursor().document() is self.doc
                and not self.editor.isReadOnly() and self.editor.isEnabled() and self.editor.isVisible()
                and self.doc.isUndoRedoEnabled() and not self.doc.signalsBlocked()
                and self._bound() and self.doc.revision() == self.revision)

    def _added(self):
        """原生编辑块可包含多个内部步骤，按真正发布的撤销命令计数。"""
        self.commands += 1

    def _overlap(self, span):
        """共享端点时不推测光标要粘在哪侧。"""
        for view in self.views:
            if not isValid(view) or view.textCursor().document() is not self.doc:
                return True
            lo, hi = _span(view.textCursor())
            if lo <= span[1] and hi >= span[0]:
                return True
        return False

    def _take(self):
        """用户曾进入待写范围就撤销，即使马上把光标移回。"""
        if self.pending and self._overlap(_span(self.pending[1])):
            self.pending = None

    def _changed(self, pos, removed, added):
        """按修改前范围检查交集，非冲突修改由 QTextCursor 原生跟踪偏移。"""
        self.revision = self.doc.revision()
        if self.busy:
            self.changes.append((pos, removed, added))
        self.last = None
        if self.pending:
            token, cursor, (lo, hi), text = self.pending
            if pos <= hi and pos + removed >= lo:
                self.pending = None
            else:
                self.pending = token, cursor, _span(cursor), text
                self._take()

    def cancel(self, token):
        """旧回调不能撤销另一代次的准备。"""
        if isValid(self) and self.pending and self.pending[0] is token and QThread.currentThread() == self.thread():
            self.pending = None
            return True
        return False

    def replay(self, token, *, redo=False):
        """只允许本次写入仍为可核实的栈顶。用户已改动时禁止跨越其历史。"""
        if (not self._ready() or self.pending or not self.last or self.last[0] is not token
                or self.last[1] != redo or self.doc.isRedoAvailable() != redo):
            return "blocked"
        _, _, span, old, new = self.last
        if self._overlap(span) or not (redo or self.doc.isUndoAvailable()):
            return "blocked"
        operation = self.doc.redo if redo else self.doc.undo
        return self._apply(token, span, old, new, operation, "redo" if redo else "undo")

    def _notification(self, lo, hi, size):
        """普通光标操作只应通知目标区间。"""
        return lo, hi - lo, size

    def _apply(self, token, span, old, new, operation, mode):
        """独立复核整份文档、用户选区及命令边界。结果不明时停止，禁止盲目回滚。"""
        lo, hi = span
        raw = _raw(self.doc.toRawText())
        if raw[2*lo:2*hi] != _raw(old):
            return "blocked"
        expected = raw[:2*lo] + _raw(new) + raw[2*hi:]
        size = len(_raw(new)) // 2
        owner = self._owners(hi, size - (hi - lo))
        notice = self._notification(lo, hi, size)
        previous = self.commands
        self.last, self.changes, self.busy = None, [], True
        try:
            operation()
            if (self.frozen or not isValid(self.doc) or not self._bound()
                    or self.commands != previous + int(mode == "write")
                    or self.changes != [notice] or _raw(self.doc.toRawText()) != expected
                    or owner != self._owners()
                    or self.doc.isRedoAvailable() != (mode == "undo")):
                self.frozen = True
                return "unknown"
            self.last = token, mode == "undo", (lo, lo + size), new, old
            return "verified"
        except Exception:
            self.frozen = True
            raise
        finally:
            self.busy = False


class TextHost(_TextTransactions):
    """用已授权的独立文档光标提交，不接收鼠标或键盘事件。"""

    def prepare(self, cursor):
        """绑定当前文档中的普通文本范围。只操作可见的授权实例。"""
        if (not self._ready() or self.pending or self.doc.isRedoAvailable()
                or not isinstance(cursor, QTextCursor) or cursor.document() is not self.doc
                or not cursor.hasSelection() or cursor.hasComplexSelection() or cursor.currentTable()
                or self._overlap(_span(cursor)) or "\ufffc" in cursor.selectedText()):
            return None
        for pos in _span(cursor):
            block = self.doc.findBlock(pos)
            if not block.layout().isValidCursorPosition(pos - block.position()):
                return None
        token = object()
        self.pending = token, QTextCursor(cursor), _span(cursor), cursor.selectedText()
        return token

    def commit(self, token, fragments):
        """短同步块内插入已就绪的多个片段，不在等待输入时持有原生事务。"""
        if not self.pending or self.pending[0] is not token or not self._ready():
            self.cancel(token)
            return "blocked"
        _, cursor, span, text = self.pending
        self.pending = None
        if (self.doc.isRedoAvailable() or self._overlap(span) or cursor.selectedText() != text
                or _span(cursor) != span or type(fragments) is not tuple or not fragments
                or not all(type(t) is str and t and "\ufffc" not in t for t in fragments)):
            return "blocked"
        payload = "".join(t.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\u2029")
                          for t in fragments)
        if payload == text:
            return "blocked"
        return self._apply(token, span, text, payload, lambda: self._insert(cursor, fragments), "write")

    @staticmethod
    def _insert(cursor, fragments):
        """只用原生编辑块，不写入用户的可见光标。"""
        cursor.beginEditBlock()
        try:
            for part in fragments:
                cursor.insertText(part)
        finally:
            cursor.endEditBlock()
