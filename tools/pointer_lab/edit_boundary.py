"""受控离屏文本宿主的分笔实验。第二路只提交已准备好的普通文本，主端事件由宿主原样派发。"""

from contextlib import contextmanager
from hashlib import sha256
import os
from unicodedata import category

from PySide6.QtCore import QEvent, QObject, QTextBoundaryFinder, QThread, Qt, Slot
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit, QWidget
from shiboken6 import isValid


def _raw(text):
    """原生位置以 UTF-16 码元计，不能用 Python 字符个数代替。"""
    return text.encode("utf-16-le")


def _plain(text):
    """单次普通文本事件，不承载段落、对象、控制码或无效代理。保留不换行空格和组合字形。"""
    return (type(text) is str and bool(text) and "\ufffc" not in text
            and all(category(ch) not in ("Cc", "Cs", "Zl", "Zp") for ch in text))


def _text_key(event, editor):
    """按原生按键语义识别可能追加的用户输入。第二路的文本限制不作用于用户。"""
    text = event.text()
    if not text or event.modifiers() in (Qt.ControlModifier, Qt.ControlModifier | Qt.ShiftModifier):
        return False
    # AltGr 可以同时带 Control 和 Alt。小键盘、切换字符组和制表键也能原生插入。
    if any(event.matches(key) for key in (QKeySequence.Undo, QKeySequence.Redo, QKeySequence.SelectAll,
                                           QKeySequence.Cut, QKeySequence.Copy, QKeySequence.Paste)):
        return False
    if text[0] == "\t":
        return not editor.tabChangesFocus()
    return category(text[0]) not in ("Cc", "Cs", "Zl", "Zp")


def _preedit(doc):
    """同一文档的任一段有未结束的输入法组合时，不接受第二路。"""
    block = doc.begin()
    while block.isValid():
        if block.layout().preeditAreaText():
            return True
        block = block.next()
    return False


class EditBoundary(QObject):
    """宿主显式授权两个控件及单一同步分发边界。没有该保证，第二路始终只读。"""

    def __init__(self, owner, peer, *, controlled=False, shared_point=False):
        app = QApplication.instance()
        if (not isinstance(app, QApplication) or app.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or app.thread() != QThread.currentThread()
                or owner is peer or type(owner) not in (QTextEdit, QPlainTextEdit) or type(owner) is not type(peer)
                or any(not isValid(v) or v.thread() != app.thread() for v in (owner, peer))):
            raise ValueError("需要自建的离屏原生控件")
        super().__init__()
        self.owner, self.peer = owner, peer
        self._root = owner.window()
        self._doc = doc = owner.document()
        self._layout = doc.documentLayout()
        self._controlled = controlled is True
        self._shared = shared_point is True
        self._lost = False
        self._phase = self._expected = self._release = self._pending = self._sealed = self._observed = None
        self._tops = {}
        self._links = []
        self._changes = []
        self._notices = self._ends = self._keys = self.user_splits = self.peer_keys = 0
        if not self._bound():
            raise ValueError("两路必须属于同一自建文档")
        self._links = [doc.contentsChanged.connect(self._changed), doc.contentsChange.connect(self._range),
                       doc.undoCommandAdded.connect(self._added)]
        for signal in (doc.undoAvailable, doc.redoAvailable, doc.modificationChanged,
                       owner.cursorPositionChanged, peer.cursorPositionChanged,
                       owner.selectionChanged, peer.selectionChanged):
            self._links.append(signal.connect(self._cancel))
        for view in (owner, peer):
            view.installEventFilter(self)

    def _bound(self):
        """宿主作用域、文档、视图和实际观察连接仍须是原来的对象。"""
        views = (self.owner, self.peer)
        return (not self._lost and isValid(self) and self.thread() == QThread.currentThread()
                and all(self._links) and all(isValid(o) and o.thread() == self.thread() and not o.signalsBlocked()
                                            for o in (*views, self._root, self._doc, self._layout))
                and self._root.windowHandle() is None and not self._root.isVisible()
                and self._doc.documentLayout() is self._layout and self._doc.isUndoRedoEnabled()
                and all(v.window() is self._root and v.document() is self._doc and v.isEnabled()
                        and not v.isReadOnly() and not v.overwriteMode() for v in views)
                and {v for v in self._root.findChildren(QWidget) if isinstance(v, (QPlainTextEdit, QTextEdit))}
                == set(views))

    @Slot()
    def _cancel(self):
        """按键、选区或保存状态改变，旧准备立即过期。"""
        self._pending = None

    @Slot()
    def _added(self):
        """记录真正的新增命令通知。它单独不足以证明撤销范围。"""
        self._notices += 1
        self._cancel()

    @Slot(int, int, int)
    def _range(self, pos, removed, added):
        """只核对本次派发产生的码元变化。"""
        if self._phase is not None:
            self._changes.append((pos, removed, added))
        self._cancel()

    @Slot()
    def _changed(self):
        """分发区间外发生的正文或块结束通知不能归给任一路。"""
        self._ends += 1
        self._observed = self._doc.revision()
        self._cancel()
        if self._phase is None:
            self._lost = True

    def eventFilter(self, watched, event):
        """只观察实际收件。主端消息不拦截、不改写、不重发。"""
        if event.type() in (QEvent.ParentChange, QEvent.InputMethod):
            self._lost = True
        if event.type() == QEvent.KeyRelease and self._phase is self.peer:
            if watched is self.peer and event is self._release and self._keys == 1:
                self._release = None
            else:
                self._lost = True
        if event.type() in (QEvent.KeyPress, QEvent.MouseButtonPress):
            self._cancel()
            if self._phase is not None:
                if watched is self._phase and event is self._expected and not self._keys:
                    self._keys += 1
                    self.peer_keys += int(watched is self.peer)
                else:
                    self._lost = True
        return False

    def _ready(self):
        """必须见证至少一次主端外层编辑完成。当前版本领先于通知时，可能正有未闭合的块。"""
        return (self._controlled and self._bound() and self._phase is None
                and self._sealed == self._observed == self._doc.revision() and not _preedit(self._doc))

    def _start(self, view, event, release=None):
        """进入原生分发区间，禁止另一路从同步回调插入。"""
        self._cancel()
        self._phase, self._expected, self._release = view, event, release
        self._notices = self._ends = self._keys = 0
        self._changes.clear()

    def _end(self):
        """只有实际收件、正文结束通知和当前修订一致，才能作为后续操作的基准。"""
        if self._release is not None:
            self._lost = True
        self._phase = self._expected = self._release = None
        if not self._bound() or self._keys != 1 or self._ends > 1 or self._notices > 1:
            self._lost = True
        elif self._ends and self._observed == self._doc.revision():
            self._sealed = self._observed

    def _adjacent(self, event):
        """只在主端原事件将延续第二路栈顶插入时，要求宿主包住这一个文本按键。"""
        if not self._tops or not self._ready() or not _text_key(event, self.owner):
            return False
        top = self._tops.get(self._doc.availableUndoSteps())
        cursor = self.owner.textCursor()
        return (top is not None and not cursor.hasSelection() and cursor.position() == top[0]
                and sha256(_raw(self._doc.toRawText())).digest() == top[1])

    @contextmanager
    def primary(self, event):
        """由专用宿主在分发原始主端 KeyPress 时调用。既不替用户投递，也不封锁其后续输入。"""
        if not self._controlled or not self._bound() or self._phase is not None:
            self._lost = True
            yield
            return
        previous = self._doc.availableUndoSteps()
        fence = self.owner.textCursor() if self._adjacent(event) else None
        self._start(self.owner, event)
        try:
            if fence is not None:
                fence.beginEditBlock()
                self.user_splits += 1
            yield
        except BaseException:
            self._lost = True
            raise
        finally:
            try:
                if fence is not None and isValid(self._doc):
                    fence.endEditBlock()
            finally:
                self._end()
            if self._notices:
                # 原生新分支已经替代高于先前位置的历史，这些旧位置不得再次生效。
                self._tops = {step: value for step, value in self._tops.items() if step <= previous}
            if fence is not None and (self._ends != 1 or self._notices != 1):
                self._lost = True

    def _target(self):
        """限无选区的纯文本插入。共享插入点必须另外授权，已有重做分支绝不截断。"""
        if not self._ready() or self._doc.isRedoAvailable():
            return None
        a, b = self.owner.textCursor(), self.peer.textCursor()
        if (a.hasSelection() or b.hasSelection() or not self._shared and a.position() == b.position()
                or any(c.currentTable() or c.block().textList() or c.currentFrame() != self._doc.rootFrame()
                       or not c.block().layout().isValidCursorPosition(c.positionInBlock()) for c in (a, b))):
            return None
        raw = _raw(self._doc.toRawText())
        if len(raw) != 2*(self._doc.characterCount()-1):
            return None
        return a.position(), b.position(), self._doc.revision(), self._doc.availableUndoSteps(), raw

    def prepare(self):
        """只发一次性凭据。准备期间没有打开原生事务。"""
        target = self._target()
        if target is None or self._pending:
            return None
        self._pending = object(), target
        return self._pending[0]

    def commit(self, ticket, text):
        """一次最短同步块内派发一组按下和释放，读回完整正文及两端光标。禁止尝试撤销。"""
        if (not isValid(self) or self.thread() != QThread.currentThread() or ticket is None
                or not self._pending or self._pending[0] is not ticket):
            return "blocked"
        (_, target), self._pending = self._pending, None
        if not _plain(text) or target != self._target():
            return "blocked"
        try:
            return self._publish(target, text)
        except Exception:
            # 控件可能已经写入，释放、收尾或回读才报错。禁止复用这次绑定或自动撤回。
            self._lost = True
            return "unknown"

    def _publish(self, target, text):
        """只在已核实的单次凭据内执行。收件、释放、内容和分组缺一均不可确认。"""
        a, b, revision, steps, raw = target
        inserted = _raw(text)
        units = len(inserted)//2
        expected = raw[:2*b] + inserted + raw[2*b:]
        # 即使原光标可用，新插入的前后缘也可能与已有字符合为一个字形。
        boundary = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, expected.decode("utf-16-le"))
        for edge in (b, b+units):
            boundary.setPosition(edge)
            if not boundary.isAtBoundary():
                return "blocked"
        event = QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, text)
        release = QKeyEvent(QEvent.KeyRelease, 0, Qt.NoModifier, text)
        cursor = self.peer.textCursor()
        self._start(self.peer, event, release)
        try:
            cursor.beginEditBlock()
            try:
                QApplication.sendEvent(self.peer, event)
                if isValid(self.peer):
                    QApplication.sendEvent(self.peer, release)
            finally:
                if isValid(self._doc):
                    cursor.endEditBlock()
        finally:
            self._end()
        state = self._target()
        if (state is None or self._changes != [(b, 0, units)] or self._notices != 1 or self._ends != 1
                or state[:3] != (a+units if a >= b else a, b+units, revision+1)
                or state[3] <= steps or state[4] != expected):
            self._lost = True
            return "unknown"
        self._tops[state[3]] = b+units, sha256(expected).digest()
        return "published"

    def close(self):
        """只拆除观察，关闭之后不再保证未来主端续写分笔。"""
        if self._phase is not None or self.thread() != QThread.currentThread():
            raise RuntimeError("须在外层分发返回后关闭")
        self._lost = True
        self._cancel()
        self._tops.clear()
        for link in self._links:
            if link:
                QObject.disconnect(link)
        self._links.clear()
        for view in (self.owner, self.peer):
            if isValid(view):
                view.removeEventFilter(self)
