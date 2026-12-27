"""独立核对原生编辑器的连续轨迹、键入、撤销和用户接管。样本只存在于离屏进程。"""

import json
from contextlib import contextmanager
from itertools import combinations, product

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, qVersion
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QMouseEvent, QTextCursor, QTextOption
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit

from .editor_lane import DocumentWitness, EditorLane
from .graphics_probe import _offscreen
from .text_probe import _check


_DOWN, _MOVE, _UP = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease
_SAMPLE = "A-abcdefghij-Z\nB-0123456789-Y\n" + "wording " * 11
_PATH = (2, 4, 7, 9, 9), (24, 22, 20, 17, 17)


class Witness(QObject):
    """从控件外观察按键和指针，用户事件与第二路事件分别计数。"""

    def __init__(self, view):
        super().__init__(view)
        self.mouse, self.keys = [], []
        view.installEventFilter(self)
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        """保留控件原有行为。"""
        if event.type() in (_DOWN, _MOVE, _UP):
            self.mouse.append(event.type())
        if event.type() in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride):
            self.keys.append(event.type())
        return False


def _point(view, offset):
    """只读地获取主视口坐标，不改变任何工具的选区。"""
    cursor = QTextCursor(view.document())
    cursor.setPosition(offset)
    point = view.cursorRect(cursor).center()
    _check(view.cursorForPosition(point).position() == offset, "视口命中不是指定字符边界")
    return point


def _mouse(view, phase, point, device=None):
    """只经 Qt 本地事件入口送到自有离屏视口。"""
    port = view.viewport()
    buttons = Qt.NoButton if phase == _UP else Qt.LeftButton
    button = Qt.NoButton if phase == _MOVE else Qt.LeftButton
    event = QMouseEvent(phase, QPointF(point), QPointF(port.mapTo(view, point)),
                        QPointF(port.mapToGlobal(point)), button, buttons, Qt.NoModifier,
                        *([device] if device else []))
    _check(QApplication.sendEvent(port, event) and event.isAccepted(), "原生鼠标事件未接收")


def _type(view, text):
    """用户原生键入，不调用插入或替换函数。"""
    for phase in (QEvent.KeyPress, QEvent.KeyRelease):
        event = QKeyEvent(phase, 0, Qt.NoModifier, text)
        QApplication.sendEvent(view, event)


def _range(view):
    """在读取时冻结方向与端点。"""
    cursor = view.textCursor()
    return cursor.anchor(), cursor.position()


def _select(view, start, end):
    """用户用原生鼠标选择，也可在没有选区时单击。"""
    _mouse(view, _DOWN, _point(view, start))
    if start != end:
        _mouse(view, _MOVE, _point(view, end))
    _mouse(view, _UP, _point(view, end))


def _peer(view, lane, start, end):
    """第二路始终从用户侧视口取点，两套工具都必须亲自处理按下与松开。"""
    token = lane.press(_point(view, start))
    if start != end:
        token = lane.advance(token, _point(view, end))
    token = lane.advance(token, _point(view, end), release=True)
    _check(token is not None and _range(lane.peer) == (start, end), "原生第二路选择失败")
    return token


@contextmanager
def _session(kind, *, wrap=None, text=_SAMPLE):
    """用同一文档和原装编辑器构造可销毁的测试现场。"""
    view = kind()
    if wrap:
        view.setWordWrapMode(wrap)
    view.witness = DocumentWitness(view)
    view.setPlainText(text)
    view.resize(470, 220)
    view.show()
    view.setFocus()
    QApplication.processEvents()
    try:
        yield view
    finally:
        view.close()
        view.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _inspect(view, lane):
    """主端独占可见焦点，第二路不得出现原生窗口句柄。"""
    _check(QApplication.focusWidget() is view and not lane.peer.isVisible()
           and lane.peer.windowHandle() is None and view.document() is lane.peer.document()
           and view.document().documentLayout().paintDevice() is view.viewport()
           and not view.horizontalScrollBar().value() and not view.verticalScrollBar().value(),
           "焦点、滚动、文档或绘制设备改变")


def _orders(kind):
    """穷举每路五帧且按住期有交叠的合并序列。每帧独立推算两个方向的选区。"""
    counts = [0, 0]
    for indices in combinations(range(10), 5):
        if indices in (tuple(range(5)), tuple(range(5, 10))):
            continue
        with _session(kind) as view:
            lane = EditorLane(view.witness)
            watch = Witness(view), Witness(lane.peer)
            paths = [[_point(view, pos) for pos in path] for path in _PATH]
            n, expected, token = [0, 0], [(0, 0), (0, 0)], None
            for i in range(10):
                side = int(i not in indices)
                j = n[side]
                point = paths[side][j]
                if side == 0:
                    _mouse(view, (_DOWN, _MOVE, _MOVE, _MOVE, _UP)[j], point)
                else:
                    token = lane.press(point) if not j else lane.advance(token, point, release=j == 4)
                    _check(token is not None, "原生采样丢失")
                n[side] += 1
                expected[side] = _PATH[side][0], _PATH[side][j]
                QApplication.processEvents()
                _inspect(view, lane)
                _check([_range(view), _range(lane.peer)] == expected and not view.document().isModified()
                       and view.toPlainText() == _SAMPLE, "原生选区串扰或提前写入")
            _check(all(w.mouse == [_DOWN, _MOVE, _MOVE, _MOVE, _UP] for w in watch), "未经过两套原生工具")
            counts[side] += 1
    return counts


def _mixed(kind):
    """同一可见控件直接接收第二设备，保留主端锚点被覆盖的反例。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        _mouse(view, _DOWN, _point(view, 2))
        _mouse(view, _MOVE, _point(view, 5))
        prior = _range(view)
        _mouse(view, _DOWN, _point(view, 24), lane.device)
        _mouse(view, _MOVE, _point(view, 22), lane.device)
        after = _range(view)
        _mouse(view, _UP, _point(view, 22), lane.device)
        _mouse(view, _UP, _point(view, 5))
        _check(prior == (2, 5) and after == (24, 22), "混投反例未复现")
        return prior, after


def _history(view, states):
    """通过编辑器逐次撤销与重做，逐笔核对整份作品和干净标记。"""
    for i in range(len(states) - 2, -1, -1):
        view.undo()
        _check(view.toPlainText() == states[i] and view.document().isModified() == (i > 0),
               "原生撤销合并或跳过了中间态")
    _check(not view.document().isUndoAvailable(), "多余的撤销步骤")
    for state in states[1:]:
        view.redo()
        _check(view.toPlainText() == state and view.document().isModified(), "原生重做结果不符")
    _check(not view.document().isRedoAvailable(), "多余的重做步骤")


def _continuous(kind, first, reverse, earlier):
    """双方按住后交替推进，先松手的一路已连续写入，另一路仍在用原始指针轨迹操作。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        watchers = Witness(view), Witness(lane.peer)
        steps = [[2, 4, 7, 9], [17, 20, 22, 24]]
        if earlier:
            steps.reverse()
        if reverse:
            steps = [path[::-1] for path in steps]
        points = [[_point(view, pos) for pos in path] for path in steps]
        states, frames, token = [_SAMPLE], [], None

        def sample(action):
            """内容与两个锚点都取自实际控件，记录仅含合成片段。"""
            QApplication.processEvents()
            _inspect(view, lane)
            _check(view.toPlainText() == states[-1], "键入未落入本路的指定范围")
            frames.append(dict(action=action, user=_range(view), peer=_range(lane.peer),
                               text=view.toPlainText().splitlines()[:2]))

        def drag(side, index, release=False):
            """另一端写入后仍使用开头确定的屏幕位置。"""
            nonlocal token
            pos = points[side][index]
            if side:
                token = lane.press(pos) if index == 0 else lane.advance(token, pos, release=release)
                _check(token is not None, "第二路被意外取消")
            else:
                _mouse(view, _UP if release else _MOVE if index else _DOWN, pos)
            sample(("peer" if side else "user") + (" up" if release else " move" if index else " down"))

        def put(side, data, lo, hi):
            """按独立推算的业务字符串验收，不把目标文本发给指针实现。"""
            nonlocal token
            before = states[-1]
            states.append(before[:lo] + data + before[hi:])
            if side:
                _check(lane.write(token, data) == "verified", "第二路原生键入未核实")
                token = lane.ticket
            else:
                _type(view, data)
            sample("peer type" if side else "user type")

        for index in (0, 1):
            for side in (0, 1):
                drag(side, index)
        drag(first, 2)
        drag(1-first, 2)
        drag(first, 3)
        drag(first, 3, True)
        lo, hi = sorted((steps[first][0], steps[first][-1]))
        put(first, "🌿", lo, hi)
        # 用户连续单字符通常由宿主合并，穿插另一端松手后的第二笔再逐条验证历史。
        if first:
            put(first, "e\u0301", lo+1, lo+1)
        else:
            _type(view, "x")
            states[-1] = states[-1][:lo+1] + "x" + states[-1][lo+1:]
            sample("user type")
        drag(1-first, 3)
        drag(1-first, 3, True)
        lo2, hi2 = sorted((steps[1-first][0], steps[1-first][-1]))
        shift = len(states[-1]) - len(_SAMPLE) if lo2 > hi else 0
        put(1-first, "K", lo2+shift, hi2+shift)
        _check([w.mouse for w in watchers] == [[_DOWN, _MOVE, _MOVE, _MOVE, _UP]] * 2
               and all(w.keys.count(QEvent.KeyPress) == w.keys.count(QEvent.KeyRelease) == (2 if i == first else 1)
                       for i, w in enumerate(watchers)), "事件泄漏或漏帧")
        _history(view, states)
        return frames

def _same_line(kind, earlier, reverse):
    """同一行内同时按住，第二路改动、撤销、重做时主端仍保持选择并继续向原坐标移动。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        a, b = (22, 17) if earlier else (17, 22)
        path = [a+3, a+2, a+1, a] if reverse else [a, a+1, a+2, a+3]
        points = [_point(view, pos) for pos in path]
        _mouse(view, _DOWN, points[0])
        token = lane.press(_point(view, b))
        for i in (1, 2):
            _mouse(view, _MOVE, points[i])
            token = lane.advance(token, _point(view, b+i))
            _check(token and _range(view) == (path[0], path[i]) and _range(lane.peer) == (b, b+i),
                   "同一行内的选择被合并")
        token = lane.advance(token, _point(view, b+3))
        token = lane.advance(token, _point(view, b+3), release=True)
        payload = "852" if earlier else "61428"
        updated = _SAMPLE[:b] + payload + _SAMPLE[b+3:]
        rect = view.cursorRect()
        for step in ("write", "undo", "redo"):
            if step == "write":
                result = lane.write(token, payload)
                lane.cancel(lane.ticket)
            else:
                result = lane.replay(token, redo=step == "redo")
            QApplication.processEvents()
            _inspect(view, lane)
            _check(result == "verified" and view.cursorRect() == rect
                   and view.toPlainText() == (_SAMPLE if step == "undo" else updated)
                   and _range(view) == (path[0], path[2]), "同一行内的历史回放改变了用户落点")
        _mouse(view, _MOVE, points[3])
        _mouse(view, _UP, points[3])
        _check(_range(view) == (path[0], path[3]), "原生拖选状态因回放提前结束")
        _type(view, "!")
        final = updated[:a] + "!" + updated[a+3:]
        _check(view.toPlainText() == final, "用户松手后续写位置错误")
        _history(view, [_SAMPLE, updated, final])
        return final.splitlines()[1]


def _alternating(kind):
    """选择结束后保持两个原生插入点，双方持续交替键入，逐笔独立撤销。"""
    with _session(kind, text="A |\nB |") as view:
        view.resize(1100, 240)
        QApplication.processEvents()
        lane = EditorLane(view.witness)
        _select(view, 2, 2)
        grant = _peer(view, lane, 6, 6)
        states, a, b = [view.toPlainText()], "", ""
        for i in range(24):
            a += chr(97 + i)
            _type(view, a[-1])
            states.append(f"A {a}|\nB {b}|")
            _check(view.toPlainText() == states[-1], "用户连续键入落点改变")
            b += chr(65 + i)
            _check(lane.write(grant, b[-1]) == "verified", "连续键入中断")
            next_grant = lane.ticket
            _check(lane.write(grant, "?") == "blocked" and lane.ticket is next_grant, "重放了旧帧")
            grant = next_grant
            states.append(f"A {a}|\nB {b}|")
            QApplication.processEvents()
            _inspect(view, lane)
            _check(view.toPlainText() == states[-1], "连续键入内容不符")
        _history(view, states)
        return len(states)-1


def _appearance(view):
    """逐字符和逐段比较实际样式，避免只比对文本。"""
    doc = view.document()
    cursor = QTextCursor(doc)
    formats = []
    for pos in range(doc.characterCount()):
        cursor.setPosition(pos)
        formats.append((cursor.blockFormat(), cursor.charFormat()))
    return formats


def _endpoints(kind, start, end, payload):
    """与完全没有第二路的原生对照比较撤销、重做的活动端、字体和后续输入落点。"""
    records = []
    for isolated in (False, True):
        with _session(kind) as view:
            doc = view.document()
            cursor = doc.find("B-0123456789-Y")
            fmt = cursor.charFormat()
            fmt.setFontItalic(True)
            cursor.setCharFormat(fmt)
            doc.clearUndoRedoStacks()
            doc.setModified(False)
            if isolated:
                lane = EditorLane(view.witness)
                token = _peer(view, lane, start, end)
                _check(lane.write(token, payload) == "verified", "带格式的同质段落未核实")
            else:
                _select(view, start, end)
                _type(view, payload)
            states = [(view.toPlainText(), _appearance(view))]
            for operation in (view.undo, view.redo):
                operation()
                states.append((view.toPlainText(), _appearance(view), _range(view), view.cursorRect()))
            _type(view, "!")
            states.append((view.toPlainText(), _range(view)))
            records.append(states)
    _check(records[0] == records[1], "撤销、重做的插入点或格式偏离单人原生基准")
    return [item[2][1] for item in records[1][1:3]]


def _adjacent(kind, isolated):
    """同格式紧邻追加会越过普通编辑块，必须验证实际的撤销中间态。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        _type(view, "a")
        before = "a" + _SAMPLE
        token = _peer(view, lane, 18, 18)
        if isolated:
            _check(lane.write(token, "P") == "verified", "相邻插入未核实")
        else:
            block = lane.peer.textCursor()
            block.beginEditBlock()
            _type(lane.peer, "P")
            block.endEditBlock()
        peer = before[:18] + "P" + before[18:]
        _select(view, 19, 19)
        _type(view, "U")
        both = peer[:19] + "U" + peer[19:]
        _check(view.toPlainText() == both, "相邻输入前置错误")
        _history(view, [_SAMPLE, before, peer, both] if isolated else [_SAMPLE, before, both])
        return 3 if isolated else 2


def _resume(kind, before, reverse):
    """第二路自行回退与重做后，用户用原选区写入，验证真实结果且不得越过用户历史。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        a, b = (17, 2) if before else (2, 17)
        _select(view, a+4 if reverse else a, a if reverse else a+4)
        rect, owner = view.cursorRect(), _range(view)
        token = _peer(view, lane, b, b+5)
        _check(lane.write(token, "Z") == "verified" and lane.cancel(lane.ticket), "回放前置失败")
        for redo in (False, True, False):
            _check(lane.replay(token, redo=redo) == "verified" and view.cursorRect() == rect,
                   "第二路回放挪动用户插入点")
            shift = -4 if before and redo else 0
            _check(_range(view) == tuple(p+shift for p in owner), "用户选区或方向串扰")
        _type(view, "!")
        _check(view.toPlainText() == _SAMPLE[:a] + "!" + _SAMPLE[a+4:]
               and lane.replay(token, redo=True) == "blocked" and not view.document().isRedoAvailable(),
               "用户续写错投或被旧分支覆盖")


def _ime(kind, mode):
    """预编辑覆盖按下前及按住期间，再由用户提交到原处。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        pos = 26 if mode == "same" else 3
        _select(view, pos, pos)
        token = lane.press(_point(view, 17)) if mode == "held" else None
        _check(mode != "held" or token is not None, "没有建立按住状态")
        QApplication.sendEvent(view, QInputMethodEvent("pin", []))
        layout = view.textCursor().block().layout()
        mark = layout.preeditAreaPosition()
        _check(layout.preeditAreaText() == "pin" and mark >= 0, "预编辑未生效")
        _check(not lane.press(_point(view, 17)) and not lane.advance(token, _point(view, 19))
               and layout.preeditAreaPosition() == mark and layout.preeditAreaText() == "pin",
               "第二路改变了预编辑")
        event = QInputMethodEvent()
        event.setCommitString("拼")
        QApplication.sendEvent(view, event)
        _check(view.toPlainText() == _SAMPLE[:pos] + "拼" + _SAMPLE[pos:] and lane.ticket is None,
               "用户提交文字错位")


def _guard(kind, case):
    """不靠业务名词识别冲突。先造出风险再核对真实文档与旧凭据。"""
    with _session(kind) as view:
        lane = EditorLane(view.witness)
        doc = view.document()
        if case in ("history", "redo"):
            _type(view, "Q")
        token = _peer(view, lane, 18, 21)
        text = "x"
        if case == "takeover":
            _select(view, 20, 20)
            _select(view, 3, 3)
        elif case == "cancel":
            _check(lane.cancel(token), "未撤销")
            new = _peer(view, lane, 18, 21)
            _check(lane.write(token, "x") == "blocked" and lane.write(new, "X") == "verified",
                   "旧凭据干扰新一轮按下")
            _inspect(view, lane)
            return
        elif case == "wrap":
            text *= 200
        elif case == "readonly":
            view.setReadOnly(True)
            view.setReadOnly(False)
        elif case == "resize":
            view.resize(490, 190)
            view.resize(470, 220)
        elif case == "same_block":
            _select(view, 25, 25)
        elif case == "new_view":
            other = kind(view)
            other.setDocument(doc)
        elif case == "rebind":
            other = kind(view)
            view.setDocument(other.document())
        elif case in ("history", "redo"):
            view.undo()
            if case == "history":
                view.redo()
        elif case == "nested":
            cursor = QTextCursor(doc)
            cursor.beginEditBlock()
        elif case == "mutate":
            doc.find("12345").insertText("12345")
        elif case == "past":
            _check(lane.write(token, "Z") == "verified", "回退前置失败")
            lane.cancel(lane.ticket)
            _select(view, 18, 18)
            _select(view, 2, 2)
            _check(lane.replay(token) == "blocked", "进入后离开仍回退旧命令")
            return
        elif case == "missed_move":
            lane.cancel(token)
            t = lane.press(_point(view, 18))
            _check(t and not lane.advance(t, _point(view, 21), release=True)
                   and not lane.ticket and not lane.frozen, "缺失移动被伪造成释放选区")
        elif case == "outside":
            lane.cancel(token)
            t = lane.press(_point(view, 18))
            _check(t and lane.advance(t, QPoint(-1, -1)) is None and not lane.ticket, "越界仍继续按住")
        elif case in ("reentrant", "reentered_back"):
            def intervene():
                """用户输入在发布槽中重入，即使事后还原了选区也须识别。"""
                _select(view, 4, 4)
                if case == "reentered_back":
                    _select(view, 0, 0)

            doc.undoCommandAdded.connect(intervene)
            expected = 4 if case == "reentrant" else 0
            _check(lane.write(token, "Z") == "unknown" and lane.frozen and not lane.ticket
                   and lane.write(token, "Z") == "blocked" and _range(view) == (expected, expected)
                   and view.toPlainText() == _SAMPLE[:18] + "Z" + _SAMPLE[21:], "同步接管被掩盖或重复写入")
            return
        else:
            raise ValueError(case)
        before = view.toPlainText(), _range(view), view.document().isRedoAvailable()
        _check(lane.write(token, text) == "blocked"
               and before == (view.toPlainText(), _range(view), view.document().isRedoAvailable()), case)
        if case == "nested":
            cursor.endEditBlock()


def _cold(kind):
    """在观察版本前已打开的编辑块不能纳入第二路，即使其中已有未通知的文字。"""
    with _session(kind) as view:
        doc = view.document()
        outer = QTextCursor(doc)
        outer.beginEditBlock()
        outer.insertText("u")
        late = DocumentWitness(view)
        for witness in (view.witness, late):
            try:
                EditorLane(witness)
            except ValueError:
                pass
            else:
                raise RuntimeError("接入前的宿主编辑块被误判为空闲")
        outer.endEditBlock()
        lane = EditorLane(late)
        for i in range(5):
            token = lane.press(_point(view, 18))
            token = lane.advance(token, _point(view, 21))
            _check(token and lane.cancel(token), "连续取消失败")
            QApplication.processEvents()
            _inspect(view, lane)
        token = _peer(view, lane, 18, 21)
        _check(lane.write(token, "Z") == "verified", "等待宿主提交后未恢复")
        _inspect(view, lane)
        _history(view, [_SAMPLE, "u"+_SAMPLE, "u"+_SAMPLE[:17]+"Z"+_SAMPLE[20:]])


def _wrap(kind):
    """非默认断行方式不能因绑定而改变。未支持的布局必须在共享文档前拒绝。"""
    for mode in (QTextOption.WrapAnywhere, QTextOption.NoWrap):
        with _session(kind, wrap=mode) as view:
            if mode == QTextOption.NoWrap:
                view.setLineWrapMode(kind.NoWrap)
            QApplication.processEvents()
            doc = view.document()

            def shapes():
                """与主端可见插入点无关的段落也参与比对。"""
                return (doc.defaultTextOption().wrapMode(), view.horizontalScrollBar().maximum(),
                        [view.cursorRect(_cursor(doc, i)) for i in range(doc.characterCount())])

            before = shapes()
            if mode == QTextOption.NoWrap:
                try:
                    EditorLane(view.witness)
                except ValueError:
                    pass
                else:
                    raise RuntimeError("未拒绝不支持的布局")
            else:
                lane = EditorLane(view.witness)
                _inspect(view, lane)
            QApplication.processEvents()
            _check(before == shapes(), "接入改变其它段落的换行")


def _cursor(doc, i):
    """指定位置只供读取视口几何。"""
    cursor = QTextCursor(doc)
    cursor.setPosition(i)
    return cursor


def main():
    """各项独立构造，不用工具自行报告的计数代替结果。"""
    app = _offscreen()
    result = dict(platform=app.platformName(), qt=qVersion())
    for kind in (QTextEdit, QPlainTextEdit):
        _wrap(kind)
        _cold(kind)
        frames = [_continuous(kind, *args) for args in product((0, 1), repeat=3)]
        endpoints = [_endpoints(kind, start, end, payload)
                     for start, end in ((17, 17), (17, 21), (21, 17)) for payload in ("x", "🌿e\u0301")]
        same_line = [_same_line(kind, *args) for args in product((0, 1), repeat=2)]
        for args in product((0, 1), repeat=2):
            _resume(kind, *args)
        guards = ("takeover past cancel wrap readonly resize same_block new_view rebind "
                  "history redo nested mutate outside missed_move reentrant reentered_back").split()
        for case in guards:
            _guard(kind, case)
        for mode in ("same", "other", "held"):
            _ime(kind, mode)
        result[kind.__name__] = dict(orders=_orders(kind), frames=frames, shared=_mixed(kind),
                                     endpoints=endpoints, alternating=_alternating(kind),
                                     adjacent=[_adjacent(kind, flag) for flag in (False, True)],
                                     resume=4, same_line=same_line, guards=guards, ime=["same", "other", "held"])
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
