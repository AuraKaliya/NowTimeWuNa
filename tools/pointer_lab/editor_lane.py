"""原生控件的双路持续编辑实验。只在自建离屏窗口中建立隐藏工具，共享同一个文档。"""

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QThread, Qt
from PySide6.QtGui import (QInputDevice, QKeyEvent, QMouseEvent, QPointingDevice,
                           QTextBlockFormat, QTextCharFormat, QTextCursor, QTextLayout)
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit
from shiboken6 import isValid

from .receiver import _input_state
from .text_host import _TextTransactions, _raw, _span


def _preediting(doc):
    """预编辑属于共享布局，不能只看两边的当前光标。"""
    block = doc.begin()
    while block.isValid():
        if block.layout().preeditAreaText():
            return True
        block = block.next()
    return False


def _state(view):
    """冻结标量，不能用随编辑自动移动的光标本身作为事后证明。"""
    cursor = view.textCursor()
    return cursor.anchor(), cursor.position(), cursor.selectedText()


def _port(view):
    """仅观察用户视口，不同步改写它的滚动位置或插入点。"""
    return (view.viewport().size().toTuple(), view.horizontalScrollBar().value(),
            view.verticalScrollBar().value(), view.document().textWidth())


def _layout(doc):
    """检查所有段的换行，首行插入点无法代表后续段落的排版。"""
    rows = []
    block = doc.begin()
    while block.isValid():
        layout = block.layout()
        rows.append(tuple((layout.lineAt(i).textLength(), layout.lineAt(i).width(), layout.lineAt(i).height())
                          for i in range(layout.lineCount())))
        block = block.next()
    return doc.defaultTextOption().wrapMode(), rows


def _stable_line(cursor, payload, owner):
    """用原行宽预排一行普通文字，拒绝可能使其它行位移的替换。"""
    lo, hi = _span(cursor)
    block = cursor.document().findBlock(lo)
    original = block.layout()
    if (block != cursor.document().findBlock(hi) or original.lineCount() != 1
            or cursor.currentTable() or cursor.currentFrame() != cursor.document().rootFrame()
            or block.textList() or original.formats() or "\ufffc" in block.text()):
        return False
    run = block.begin()
    while not run.atEnd():
        if run.fragment().charFormat() != cursor.charFormat():
            return False
        run += 1
    raw = _raw(block.text())
    updated = raw[:2*(lo - block.position())] + _raw(payload) + raw[2*(hi - block.position()):]
    layout = QTextLayout(updated.decode("utf-16-le"), cursor.charFormat().font())
    layout.setTextOption(original.textOption())
    layout.beginLayout()
    line = layout.createLine()
    ref = original.lineAt(0)
    line.setPosition(ref.position())
    line.setLeadingIncluded(ref.leadingIncluded())
    line.setLineWidth(ref.width())
    fits = (not layout.createLine().isValid() and line.height() == ref.height()
            and line.naturalTextWidth() <= ref.width())
    layout.endLayout()
    if not fits or owner.selectionEnd() < block.position() or owner.selectionStart() >= block.position()+block.length():
        return fits
    # 同一行还要验证用户所指字形的每个合法边界。跨段、对齐不明或光标像素将改变时不写入。
    if (owner.selectionStart() < block.position() or owner.selectionEnd() >= block.position()+block.length()
            or block.blockFormat().alignment() != Qt.AlignLeft):
        return False
    shift = (len(updated) - len(raw)) // 2 if owner.selectionStart() > hi else 0
    for pos in range(owner.selectionStart(), owner.selectionEnd()+1):
        offset = pos - block.position()
        if original.isValidCursorPosition(offset) and (
                not layout.isValidCursorPosition(offset+shift)
                or ref.cursorToX(offset)[0] != line.cursorToX(offset+shift)[0]):
            return False
    return True


class DocumentWitness(QObject):
    """从最近一次实际文档通知建立版本基准。接入时直接读 revision 无法识别已打开的编辑块。"""

    def __init__(self, editor):
        if (type(editor) not in (QTextEdit, QPlainTextEdit) or QApplication.platformName() != "offscreen"
                or QThread.currentThread() != editor.thread()):
            raise ValueError("需要离屏原生文本控件")
        super().__init__(editor)
        self.doc, self.revision = editor.document(), None
        self.doc.contentsChange.connect(self._observed)

    def _observed(self, pos, removed, added):
        """忽略纯布局通知。没有原生版本证据时保持只读。"""
        if removed or added:
            self.revision = self.doc.revision()

    def current(self):
        """见证与控件的绑定必须仍然有效。"""
        return (isValid(self) and QThread.currentThread() == self.thread() and isValid(self.doc)
                and self.parent().document() is self.doc and self.doc.revision() == self.revision)


class EditorLane(_TextTransactions):
    """专用窗口的一条原生输入流。每个成功采样发放下一帧的凭据，旧回调无效。"""

    def __init__(self, witness):
        if not isinstance(witness, DocumentWitness) or not witness.current():
            raise ValueError("尚未观察到当前文档的完整版本")
        editor = witness.parent()
        super().__init__(editor)
        self.witness = witness
        self.sending = self.released = False
        self.origin = None
        self.device = QPointingDevice("peer", 7602, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "offscreen", parent=self)
        editor.viewport().installEventFilter(self)
        for bar in (editor.horizontalScrollBar(), editor.verticalScrollBar()):
            bar.valueChanged.connect(self._stop)
        if not self._ready():
            raise ValueError("需要空闲且无预编辑的离屏文档")
        self.doc.redoAvailable.connect(self._history)
        self._attach()

    def _attach(self):
        """只绑定一次。反复卸载文档可能清空共享布局的绘制设备。"""
        initial, editor = self._snapshot(), self.editor
        layout = _layout(self.doc)
        self.peer = type(editor)(editor)
        self.peer.setWindowFlag(Qt.Window, True)
        self.peer.hide()
        self.peer.setFont(editor.font())
        self.peer.setLineWrapMode(editor.lineWrapMode())
        self.peer.setWordWrapMode(editor.wordWrapMode())
        self.peer.setAttribute(Qt.WA_DontShowOnScreen)
        self.peer.setAttribute(Qt.WA_NoMousePropagation)
        self.peer.setFocusPolicy(Qt.NoFocus)
        self.peer.setAcceptDrops(False)
        self.peer.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.peer.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.peer.resize(editor.size())
        self.peer.viewport().resize(editor.viewport().size())
        self.peer.setDocument(self.doc)
        self.registered = (editor, self.peer)
        if not self._ready() or self._snapshot() != initial or layout != _layout(self.doc):
            self.frozen = True
            raise RuntimeError("绑定已改变用户文档或视口")

    def _snapshot(self):
        """核对接入和指针移动没有提前编辑或改变原输入状态。"""
        return (_input_state(), _state(self.editor), _port(self.editor), self.editor.cursorRect(),
                self.doc.revision(), self.doc.isModified(), self.doc.availableUndoSteps(),
                self.doc.availableRedoSteps(), self.doc.toRawText())

    def _take(self):
        """用户曾触碰目标，既有写入的回退资格也随之失效。"""
        super()._take()
        if self.last and self._overlap(self.last[2]):
            self.last = None

    def _history(self, available):
        """用户撤销后即使马上重做，上一代次也不能继续。"""
        if available and not self.busy:
            self._stop()

    def _stop(self, *_):
        """只作废本端手势，绝不向用户补发释放或恢复旧选区。"""
        self.pending = self.last = None
        if self.sending or self.busy:
            self.frozen = True

    def eventFilter(self, watched, event):
        """不拦截用户行为。即使预编辑或视口变化已恢复，也必须重新按下。"""
        if (self.sending or self.busy) and event.type() in (
                QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease,
                QEvent.MouseButtonDblClick, QEvent.KeyPress, QEvent.KeyRelease, QEvent.Wheel):
            self._stop()
        if event.type() in (QEvent.InputMethod, QEvent.Resize, QEvent.FocusOut, QEvent.ReadOnlyChange,
                            QEvent.EnabledChange, QEvent.Hide, QEvent.ParentChange):
            self._stop()
        return False

    def _ready(self):
        """守住原流焦点、文档版本、输入法和原生撤销分支。"""
        return (not self.sending and super()._ready() and self.witness.current() and not _preediting(self.doc)
                and self.doc.documentLayout().paintDevice() is self.editor.viewport()
                and self.editor.hasFocus() and not self.editor.overwriteMode()
                and self.editor.lineWrapMode() == type(self.editor).WidgetWidth
                and self.editor.wordWrapMode() == self.doc.defaultTextOption().wrapMode()
                and (not hasattr(self, "peer") or not self.peer.isVisible()))

    @property
    def ticket(self):
        """只有当前一步可继续，超时重复提交不能再次写入。"""
        return self.pending[0] if self.pending else None

    def _arm(self):
        """跟踪真实工具的原生选区，文档前方用户输入由 Qt 自行校正端点。"""
        cursor = self.peer.textCursor()
        self.pending = object(), cursor, _span(cursor), cursor.selectedText()
        self._take()
        return self.ticket

    def _valid(self, token):
        """每次移动、释放和写前都重新核对原生选择、目标身份和方向。"""
        if token is None or token is not self.ticket or not self._ready():
            return False
        _, cursor, span, text = self.pending
        return (not self.doc.isRedoAvailable() and _port(self.editor) == self.origin
                and not self._overlap(span) and span == _span(cursor)
                and (cursor.anchor(), cursor.position(), text) == _state(self.peer))

    def press(self, point):
        """首帧绑定全新的私有交互状态，禁止从上轮选区启动拖放。"""
        if not self._ready() or self.pending or self.doc.isRedoAvailable():
            return None
        cursor = self.peer.textCursor()
        if cursor.hasSelection():
            # 仅清空本端旧选区，不指定新落点，新的锚点、方向和长度都由原生鼠标工具产生。
            before = self._snapshot()
            cursor.clearSelection()
            self.peer.setTextCursor(cursor)
            if not self._ready() or before != self._snapshot():
                self.frozen = True
                return None
        self.origin = _port(self.editor)
        self.released = False
        return self._mouse(QEvent.MouseButtonPress, point)

    def advance(self, token, point, *, release=False):
        """松手只结束选择，不触发隐式写入。"""
        if not isValid(self) or self.thread() != QThread.currentThread() or token is None or token is not self.ticket:
            return None
        if self.released or not self._valid(token):
            self.cancel(token)
            return None
        self.released = release
        return self._mouse(QEvent.MouseButtonRelease if release else QEvent.MouseMove, point)

    def _mouse(self, phase, point):
        """按文档位置在工具视口复核命中。所有选区由原生鼠标处理生成。"""
        previous, self.pending = self.pending, None
        if not isinstance(point, QPoint) or not self.editor.viewport().rect().contains(point):
            return None
        hit = self.editor.cursorForPosition(point)
        pos = hit.position()
        if phase == QEvent.MouseButtonRelease and pos != previous[1].position():
            # 原生选择只跟随移动，不用松手坐标推测漏掉的最后一帧。
            return None
        anchor = previous[1].anchor() if previous else pos
        if self._overlap((min(anchor, pos), max(anchor, pos))) or hit.currentTable():
            return None
        port = self.peer.viewport()
        local = self.peer.cursorRect(hit).center()
        if not port.rect().contains(local) or self.peer.cursorForPosition(local).position() != pos:
            return None
        button = Qt.NoButton if phase == QEvent.MouseMove else Qt.LeftButton
        buttons = Qt.NoButton if phase == QEvent.MouseButtonRelease else Qt.LeftButton
        event = QMouseEvent(phase, QPointF(local), QPointF(port.mapTo(self.peer, local)),
                            QPointF(port.mapToGlobal(local)), button, buttons, Qt.NoModifier, self.device)
        before = self._snapshot()
        self.sending = True
        try:
            accepted = QApplication.sendEvent(port, event) and event.isAccepted()
        finally:
            self.sending = False
        if (not accepted or self.frozen or not self._ready() or before != self._snapshot()
                or _state(self.peer)[:2] != (anchor, pos)):
            self.frozen = True
            return None
        return self._arm()

    def _notification(self, lo, hi, size):
        """空段落格式合并会产生整段通知，正文仍按精确目标范围复核。"""
        block = self.doc.findBlock(lo)
        return block.position(), block.length(), block.length() + size - (hi - lo)

    def replay(self, token, *, redo=False):
        """回放仅允许栈顶归属仍明确的本端命令，同时复查用户的可见插入位置。"""
        if not self._ready() or not self.last or self.last[0] is not token:
            return "blocked"
        lo, hi = self.last[2]
        current = QTextCursor(self.doc)
        current.setPosition(lo)
        current.setPosition(hi, QTextCursor.KeepAnchor)
        if not _stable_line(current, self.last[4], self.editor.textCursor()):
            return "blocked"
        guard = _input_state(), self.editor.cursorRect(), _port(self.editor)
        result = super().replay(token, redo=redo)
        if result == "verified" and (self.frozen or not self._ready()
                                     or guard != (_input_state(), self.editor.cursorRect(), _port(self.editor))):
            self.frozen = True
            self.last = None
            return "unknown"
        return result

    def write(self, token, text):
        """原生键入一笔，确认后可用新凭据持续键入。编辑块不跨异步间隔。"""
        if (not isValid(self) or self.thread() != QThread.currentThread() or token is None
                or token is not self.ticket or not self.released or not self._valid(token)
                or type(text) is not str or not text or not text.isprintable() or "\ufffc" in text):
            self.cancel(token)
            return "blocked"
        _, cursor, span, old = self.pending
        self.pending = None
        if old == text or not _stable_line(cursor, text, self.editor.textCursor()):
            return "blocked"
        guard = _input_state(), self.editor.cursorRect(), _port(self.editor)
        result = self._apply(token, span, old, text, lambda: self._type(text, span), "write")
        if (result != "verified" or self.frozen or not self._ready()
                or guard != (_input_state(), self.editor.cursorRect(), _port(self.editor))
                or _state(self.peer)[:2] != (span[0] + len(_raw(text)) // 2,) * 2):
            self.frozen = True
            self.last = None
            return "unknown"
        self._arm()
        return "verified"

    def _type(self, payload, span):
        """真实按键交给原生控件。空格式合并只隔开紧随其后的同格式用户输入。"""
        lo, hi = span
        before = _raw(self.doc.toRawText())
        end = lo + len(_raw(payload)) // 2
        cursor = self.peer.textCursor()
        cursor.beginEditBlock()
        try:
            for phase in (QEvent.KeyPress, QEvent.KeyRelease):
                event = QKeyEvent(phase, 0, Qt.NoModifier, payload)
                ok = QApplication.sendEvent(self.peer, event)
                if phase == QEvent.KeyPress and (not ok or not event.isAccepted()):
                    self.frozen = True
                    return
            if _raw(self.doc.toRawText()) == before[:2*lo] + _raw(payload) + before[2*hi:]:
                # 只合并空字符格式会让重做后的光标多走一次插入长度。
                # 先以空段落格式重置原生历史中的连续长度，独立核对格式与回放落点。
                fence = self.peer.textCursor()
                fence.mergeBlockFormat(QTextBlockFormat())
                fence.setPosition(lo)
                fence.setPosition(end, QTextCursor.KeepAnchor)
                fence.mergeCharFormat(QTextCharFormat())
        finally:
            cursor.endEditBlock()
