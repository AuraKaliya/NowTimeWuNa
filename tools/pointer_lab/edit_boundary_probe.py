"""两路共享原生文档的分笔对照。只在专用离屏应用内发原生事件，撤销重做始终由验收宿主执行。"""

from contextlib import contextmanager
from hashlib import sha256
import json
import os

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, qVersion
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit

from .edit_boundary import EditBoundary
from .receipt_probe import _block, _check, _ctrl, _enter, _key, _read, _session


def _signature(event):
    """只记录专用宿主的合成按键，用于核对原事件未吞掉、复制或改写。"""
    return event.type().value, event.key(), event.text(), event.modifiers().value


class _Arrival(QObject):
    """原端实际收件计数独立于分笔逻辑。"""

    def __init__(self, owner):
        super().__init__(owner)
        self.received = []
        owner.installEventFilter(self)

    def eventFilter(self, watched, event):
        """只记录原始消息，不消费事件。"""
        if event.type() in (QEvent.KeyPress, QEvent.KeyRelease):
            self.received.append(_signature(event))
        return False


class _Host(QApplication):
    """自建宿主显式提供原始主端输入的外层分发边界。不会给其它应用安装任何钩子。"""

    owner = boundary = None

    def notify(self, receiver, event):
        """原事件始终由原接收端处理一次。仅在授权期间给观察器提供分发的开始与结束。"""
        if self.owner is not None and receiver is self.owner and event.type() in (QEvent.KeyPress, QEvent.KeyRelease):
            self.sent.append(_signature(event))
            if self.boundary is not None and event.type() == QEvent.KeyPress:
                with self.boundary.primary(event):
                    return super().notify(receiver, event)
        return super().notify(receiver, event)


@contextmanager
def _pair(kind, *, controlled=True, shared=True):
    """每例重新建立原生文档和原始视图。独立观察器只接收根部件。"""
    app = QApplication.instance()
    with _session(kind) as (_, primary, peer, witness):
        arrival = _Arrival(primary)
        gate = EditBoundary(primary, peer, controlled=controlled, shared_point=shared)
        app.sent = []
        app.owner, app.boundary = primary, gate
        try:
            yield primary, peer, witness, gate
            _check(arrival.received == app.sent, "原端按键和实际送达不符")
        finally:
            app.owner = app.boundary = None
            gate.close()


def _state(a, b):
    """冻结控件和文档的公开读数，方便判断拒绝前后现场是否保持。"""
    doc = a.document()
    return dict(text=doc.toRawText(), revision=doc.revision(), undo=doc.availableUndoSteps(),
                redo=doc.availableRedoSteps(), canUndo=doc.isUndoAvailable(), canRedo=doc.isRedoAvailable(),
                modified=doc.isModified(), cursor=[(v.textCursor().anchor(), v.textCursor().position()) for v in (a, b)])


def _record(frames, a, b, watch, action, operation, expected, evidence):
    """独立观察后再比对输入轨迹。状态标签不能代替实际文档内容。"""
    returned = []
    result = _read(watch, lambda: returned.append(operation()))
    state = _state(a, b)
    _check(a.document() is b.document() and state["text"] == expected
           and result["evidence"] == evidence and result["after"]
           and all(result["after"][k] == state[k] for k in ("revision", "undo", "redo", "canUndo", "canRedo"))
           and result["after"]["digest"] == sha256(expected.encode("utf-16-le")).hexdigest(),
           f"{action} 原生状态、目标或独立观察不符 {state} {result}")
    frames.append(dict(action=action, **state, evidence=result["evidence"], compared=result["compared"],
                       notifications=result["events"].count(("added",))))
    if returned[0] is not None:
        frames[-1]["publication"] = returned[0]


def _replay(frames, a, b, watch, versions):
    """每例到达最终作品之后，才由宿主完整验收全部撤销和重做。"""
    _check(a.document().toRawText() == versions[-1] and not a.document().isRedoAvailable(), "回放起点错误")
    for objective in versions[-2::-1]:
        _record(frames, a, b, watch, "undo", lambda: _ctrl(a, Qt.Key_Z), objective, "steps_down")
    _check(not a.document().isUndoAvailable() and a.document().isRedoAvailable(), "遗漏原生命令")
    for objective in versions[1:]:
        _record(frames, a, b, watch, "redo", lambda: _ctrl(a, Qt.Key_Y), objective, "steps_up")
    _check(not a.document().isRedoAvailable(), "仍有未回放的历史")


def _submit(gate, text):
    """只投递一次，旧票和伪票都不能重入。"""
    ticket = gate.prepare()
    _check(ticket and not gate.prepare() and gate.commit(object(), text) == "blocked", "凭据不可唯一消费")
    status = gate.commit(ticket, text)
    _check(status == "published" and gate.commit(ticket, text) == "blocked", "未确认真实提交")
    return status


def _trial(kind, mode):
    """原端先写，第二路同步插入，原端继续两次。跨位置、回放和分叉都核对整份正文。"""
    away = mode in ("elsewhere", "return_to_edge", "paragraphs")
    opening, insertion, first, last = ("甲", "轨🌍", "左", "右") if mode == "unicode" else ("A", "p", "C", "D")
    if mode == "joined_glyph":
        insertion = "👩\u200d🎨\u00a0"
    frames = []
    with _pair(kind, shared=not away) as (a, b, watch, gate):
        versions = [""]
        if mode == "paragraphs":
            _record(frames, a, b, watch, "user", lambda: _key(a, "head"), "head", "notice")
            _record(frames, a, b, watch, "user enter", lambda: _enter(a), "head\u2029", "notice")
            versions.extend(("head", "head\u2029"))
        initial = versions[-1] + opening
        _record(frames, a, b, watch, "user", lambda: _key(a, opening), initial, "notice")
        if away:
            _ctrl(b, Qt.Key_Home)
        state = insertion+initial if away else initial+insertion
        _record(frames, a, b, watch, "peer", lambda: _submit(gate, insertion), state, "notice")
        versions.extend((initial, state))
        if mode == "two_private":
            state += "q"
            _record(frames, a, b, watch, "peer", lambda: _submit(gate, "q"), state, "notice")
            versions.append(state)
        if mode == "return_to_edge":
            _ctrl(a, Qt.Key_Home)
            _key(a, code=Qt.Key_Right)
        if mode == "restored":
            _record(frames, a, b, watch, "user undo", lambda: _ctrl(a, Qt.Key_Z), initial, "steps_down")
            _check(not gate.prepare() and a.document().isRedoAvailable(), "覆盖了宿主已有的重做分支")
            _record(frames, a, b, watch, "user redo", lambda: _ctrl(a, Qt.Key_Y), state, "steps_up")
        for i, piece in enumerate((first, last)):
            state = state[:-1]+piece+initial if mode == "return_to_edge" else state+piece
            _record(frames, a, b, watch, "user", lambda: _key(a, piece), state, "content_only" if i else "notice")
        versions.append(state)
        if mode in ("alternating", "paragraphs"):
            # 目标仍留在首段时，第二路在自己的上次写入后追加，不跟随主端的末段光标。
            state = state[:1]+"Q"+state[1:] if mode == "paragraphs" else state+"Q"
            _record(frames, a, b, watch, "peer", lambda: _submit(gate, "Q"), state, "notice")
            versions.append(state)
            for i, piece in enumerate(("E", "F")):
                state += piece
                _record(frames, a, b, watch, "user", lambda: _key(a, piece), state,
                        "content_only" if i else "notice")
            versions.append(state)
        if mode in ("branch", "drop_branch"):
            for _ in range(2 if mode == "drop_branch" else 1):
                versions.pop()
                _record(frames, a, b, watch, "user undo", lambda: _ctrl(a, Qt.Key_Z), versions[-1], "steps_down")
                _check(not gate.prepare() and a.document().isRedoAvailable(), "第二路截断了用户分支")
            versions.append(versions[-1]+"E")
            _record(frames, a, b, watch, "user branch", lambda: _key(a, "E"), versions[-1], "notice")
            _check(not a.document().isRedoAvailable(), "旧分支复活")
        # 验收前可把主端光标移到其它位置，原生回放仍必须按命令对象而不是当前光标位置执行。
        if mode in ("elsewhere", "paragraphs"):
            _ctrl(a, Qt.Key_Home)
            _check(a.textCursor().position() == 0 and b.textCursor().position() != 0, "光标落点未分离")
        _replay(frames, a, b, watch, versions)
        splits = 0 if mode in ("elsewhere", "paragraphs") else 2 if mode in ("branch", "alternating") else 1
        _check(gate.peer_keys == (2 if mode in ("two_private", "alternating", "paragraphs") else 1)
               and gate.user_splits == splits,
               "出现额外输入或分组")
        return dict(mode=mode, frames=frames, splits=gate.user_splits, peerKeys=gate.peer_keys,
                    ownerEvents=len(QApplication.instance().sent), versions=versions)


def _control(kind, mode):
    """同一段输入的无保护、只保护前沿、提前卸载和宿主强行合并反例。"""
    with _pair(kind) as (a, b, watch, gate):
        _key(a, "A")
        if mode == "raw":
            _key(b, "p")
        elif mode == "private_only":
            _block(b, lambda: _key(b, "p"))
        else:
            _submit(gate, "p")
        before = _state(a, b)
        if mode == "detach":
            QApplication.instance().boundary = None
            gate.close()
        if mode == "forced_join":
            cursor = a.textCursor()
            cursor.joinPreviousEditBlock()
            _check(gate.prepare() is None, "外部合并中的版本仍被接纳")
        _key(a, "C")
        if mode == "forced_join":
            cursor.endEditBlock()
        _key(a, "D")
        final = _state(a, b)
        _check(final["text"] == "ApCD", "反例未完成原生输入")
        versions = ["", "ApCD"] if mode == "raw" else ["", "A", "ApCD"]
        frames = []
        _replay(frames, a, b, watch, versions)
        return dict(mode=mode, before=before, final=final, frames=frames)


def _ambiguous(kind, closed):
    """独立负对照。冷接入所见相同，故意不启用保护以证明嵌入用户未闭合块的后果。"""
    with _session(kind) as (_, a, b, _):
        _key(a, "A")
        outer = a.textCursor()
        outer.beginEditBlock()
        _key(a, "B")
        if closed:
            outer.endEditBlock()
        snapshot = _state(a, b)
        snapshot["blockRevision"] = a.document().firstBlock().revision()
        snapshot["html"] = sha256(a.document().toHtml().encode()).hexdigest()
        late = EditBoundary(a, b, controlled=True, shared_point=True)
        accepted = late.prepare() is not None
        _check(not accepted and not late.peer_keys, "未见证边界的冷接入被放行")
        late.close()
        _block(b, lambda: _key(b, "p"))
        if not closed:
            outer.endEditBlock()
        final = _state(a, b)
        _ctrl(a, Qt.Key_Z)
        undone = _state(a, b)
        _check(final["text"] == "ABp" and undone["text"] == ("AB" if closed else "A"),
               "无法重现已有用户块对撤销范围的影响")
        _ctrl(a, Qt.Key_Y)
        _check(_state(a, b)["text"] == "ABp", "原生重做未恢复")
        return dict(closed=closed, snapshot=snapshot, accepted=accepted, final=final, undo=undone)


def _deny(kind, mode):
    """检查动笔前就能识别的风险。拒绝前后须逐项相同，第二路收件数始终为零。"""
    with _pair(kind, controlled=mode != "unmanaged", shared=mode != "shared") as (a, b, _, gate):
        _key(a, "A")
        doc = a.document()
        cursor = a.textCursor()
        early = mode in ("pending_block", "cursor_aba", "user_writes", "disconnect", "lost_scope")
        ticket = gate.prepare() if early else None
        if early:
            _check(ticket, "拒绝用例未建立有效的早期准备")
        depth = 0
        if mode in ("open", "filled", "nested", "pending_block", "join"):
            if mode == "join":
                cursor.joinPreviousEditBlock()
            else:
                cursor.beginEditBlock()
            depth = 1
            if mode == "nested":
                cursor.beginEditBlock()
                depth += 1
            if mode in ("filled", "nested"):
                _key(a, "B")
        elif mode == "cursor_aba":
            _key(a, code=Qt.Key_Left)
            _key(a, code=Qt.Key_Right)
        elif mode == "user_writes":
            _key(a, "B")
        elif mode == "disconnect":
            _check(QObject.disconnect(gate._links[0]), "信号断开未生效")
        elif mode == "lost_scope":
            third = kind(a.window())
            third.setDocument(doc)
        elif mode == "selected":
            _ctrl(a, Qt.Key_A)
        elif mode == "read_only":
            b.setReadOnly(True)
        elif mode == "branch":
            _ctrl(a, Qt.Key_Z)
        elif mode == "blocked":
            blocker = QSignalBlocker(doc)
        elif mode not in ("unmanaged", "shared"):
            raise ValueError(mode)
        before = _state(a, b)
        if not early:
            ticket = gate.prepare()
            _check(ticket is None, "已知风险仍可准备")
        status = gate.commit(ticket, "p")
        after = _state(a, b)
        _check(status == "blocked" and not gate.peer_keys and before == after, f"{mode} 拒绝前已经写入")
        if mode == "blocked":
            blocker.unblock()
        for _ in range(depth):
            cursor.endEditBlock()
        if depth:
            _key(a, "C")
            _check(doc.toRawText() == before["text"]+"C", "拒绝后用户不能继续编辑")
        return dict(mode=mode, early=early, status=status, peerKeys=gate.peer_keys,
                    before=before, after=after, afterUser=doc.toRawText())


def _reentry(kind):
    """违反同步分发约定，主端在第二路原事件内重入。不得阻止主端、追发私有事件或盲目回滚。"""
    with _pair(kind) as (a, b, _, gate):
        _key(a, "A")

        class Interrupt(QObject):
            def eventFilter(self, watched, event):
                """只在自建的第二路按键内嵌套一个主端真实按键。"""
                if event.type() == QEvent.KeyPress:
                    _key(a, "Y")
                return False

        trigger = Interrupt(b)
        b.installEventFilter(trigger)
        token = gate.prepare()
        result = gate.commit(token, "p")
        actual = _state(a, b)
        _check(result == "unknown" and actual["text"] == "AYp" and gate.peer_keys == 1
               and not gate.prepare() and gate.commit(token, "p") == "blocked", "重入被误报成功或重复执行")
        _key(a, "C")
        _check(a.document().toRawText() == "AYpC", "未知结果阻断用户")
        return dict(status=result, actual=actual, peerKeys=gate.peer_keys, continued=a.document().toRawText())


def _keyboard(kind, mode, text, code, modifiers):
    """对照同一按键在只保护第二路及双向分组时的真实撤销，复核重做与分叉后所有版本。"""
    with _pair(kind, controlled=False) as (a, b, _, _):
        _key(a, "A")
        _block(b, lambda: _key(b, "p"))
        _key(a, text, code, modifiers)
        _key(a, "D")
        _check(a.document().toRawText() == "Ap"+text+"D", "原生按键未进入文档")
        _ctrl(a, Qt.Key_Z)
        merged = a.document().toRawText()
        _check(merged == "A", "原生续写的合并行为已变化")
    with _pair(kind) as (a, b, watch, gate):
        _key(a, "A")
        _submit(gate, "p")
        _key(a, text, code, modifiers)
        _key(a, "D")
        final = a.document().toRawText()
        _check(final == "Ap"+text+"D", "分笔改变了按键结果")
        _ctrl(a, Qt.Key_Z)
        undo = a.document().toRawText()
        _check(undo == "Ap" and not gate.prepare(), "主端撤销吞掉另一笔或允许覆盖重做")
        _ctrl(a, Qt.Key_Y)
        _check(a.document().toRawText() == final, "重做未恢复原始按键")
        _ctrl(a, Qt.Key_Z)
        _key(a, text, code, modifiers)
        _key(a, "E")
        branch = "Ap"+text+"E"
        _check(not a.document().isRedoAvailable() and gate.user_splits == 2, "旧分支或续写分组异常")
        frames = []
        _replay(frames, a, b, watch, ["", "A", "Ap", branch])
        _check(gate.peer_keys == 1 and gate.prepare() is not None, "续写后分笔观察丢失")
        return dict(mode=mode, original=final, mergedUndo=merged, undo=undo, branch=branch,
                    splits=gate.user_splits, replay=[f["text"] for f in frames])


def _shortcuts(kind):
    """含文本载荷的控制快捷键仍由宿主解释。选择、导航和两种原生重做不打开额外编辑块。"""
    with _pair(kind) as (a, b, _, gate):
        _key(a, "A")
        _submit(gate, "p")
        actions = [
            ("p", Qt.Key_P, Qt.ControlModifier, "Ap", ""),
            ("a", Qt.Key_A, Qt.ControlModifier, "Ap", "Ap"),
            ("", Qt.Key_Right, Qt.NoModifier, "Ap", ""),
            ("z", Qt.Key_Z, Qt.ControlModifier, "A", ""),
            ("z", Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier, "Ap", ""),
            ("z", Qt.Key_Z, Qt.ControlModifier, "A", ""),
            ("y", Qt.Key_Y, Qt.ControlModifier, "Ap", ""),
        ]
        states = []
        for text, code, modifiers, expected, selection in actions:
            _key(a, text, code, modifiers)
            actual = a.document().toRawText(), a.textCursor().selectedText()
            _check(actual == (expected, selection) and not gate.user_splits, "控制按键或原生选择被改写")
            states.append(actual)
        _check(gate.prepare() is not None, "控制快捷键破坏了正常观察")
        return dict(states=states, splits=gate.user_splits, ownerEvents=len(QApplication.instance().sent))


def _cursor_guard(kind, mode, original, position, inserted):
    """拒绝代理对、组合字形内部的光标，及会在相邻原文上延展的第二路插入。"""
    with _pair(kind) as (a, b, _, gate):
        _key(a, original)
        cursor = b.textCursor()
        cursor.setPosition(position)
        b.setTextCursor(cursor)
        before = _state(a, b)
        token = gate.prepare()
        _check(before["text"] == original and before["cursor"][1] == (position, position)
               and (token is not None) == mode.startswith("join_"), "组合字形反例前提不符")
        result = gate.commit(token, inserted)
        _check(result == "blocked" and not gate.peer_keys and before == _state(a, b),
               "无效光标已经写入或破坏原文")
        _ctrl(b, Qt.Key_End)
        _submit(gate, "p")
        _check(a.document().toRawText() == original+"p", "回到有效边界后位置错误")
        _ctrl(a, Qt.Key_Z)
        _check(a.document().toRawText() == original, "撤销覆盖了已有组合字形")
        return dict(mode=mode, text=original, position=position, status=result, afterUndo=a.document().toRawText())


def _delivery_fault(kind, mode):
    """投递后出现异常或释放未到达，不能把已经出现的文本当作已确认提交。"""
    with _pair(kind) as (a, b, _, gate):
        _key(a, "A")
        seen = []

        class Interrupt(QObject):
            def eventFilter(self, watched, event):
                """只在测试控件中打断一次，随后移除故障源。"""
                if event.type() in (QEvent.KeyPress, QEvent.KeyRelease):
                    seen.append(event.type().name)
                    if event.type() == (QEvent.KeyPress if mode == "press_error" else QEvent.KeyRelease):
                        if mode == "release_swallowed":
                            return True
                        raise RuntimeError("合成回执异常")
                return False

        trigger = Interrupt(b)
        b.installEventFilter(trigger)
        try:
            token = gate.prepare()
            status = gate.commit(token, "p")
        finally:
            b.removeEventFilter(trigger)
        actual = _state(a, b)
        expected = ["KeyPress"] if mode == "press_error" else ["KeyPress", "KeyRelease"]
        _check(status == "unknown" and seen == expected and actual["text"] == "Ap"
               and gate.commit(token, "p") == "blocked" and gate.prepare() is None
               and actual == _state(a, b), "投递异常后丢失现场或仍能继续写入")
        _key(a, "C")
        _check(a.document().toRawText() == "ApC" and gate.prepare() is None, "错误处理干扰用户或恢复旧权限")
        return dict(mode=mode, status=status, arrivals=seen, text=actual["text"],
                    continued=a.document().toRawText(), peerKeys=gate.peer_keys)


def _run(kind):
    """正例、对照、拒绝和不确定结果均独立重建文档。"""
    trials = [_trial(kind, mode) for mode in ("adjacent", "elsewhere", "return_to_edge", "two_private",
                                             "alternating", "paragraphs",
                                             "unicode", "joined_glyph", "restored", "branch", "drop_branch")]
    controls = [_control(kind, mode) for mode in ("raw", "private_only", "detach", "forced_join")]
    ambiguous = [_ambiguous(kind, closed) for closed in (True, False)]
    _check(ambiguous[0]["snapshot"] == ambiguous[1]["snapshot"], "发现可区别冷接入的公开快照")
    denied = [_deny(kind, mode) for mode in ("unmanaged", "shared", "open", "filled", "nested", "join",
                                            "pending_block", "cursor_aba", "user_writes", "disconnect",
                                            "lost_scope", "selected", "read_only", "branch", "blocked")]
    keyboard = [_keyboard(kind, *case) for case in (
        ("keypad", "1", Qt.Key_1, Qt.KeypadModifier),
        ("shift_keypad", "2", Qt.Key_2, Qt.KeypadModifier | Qt.ShiftModifier),
        ("altgr", "@", Qt.Key_Q, Qt.ControlModifier | Qt.AltModifier),
        ("group", "Ω", 0, Qt.GroupSwitchModifier),
        ("alt", "x", Qt.Key_X, Qt.AltModifier),
        ("meta", "G", Qt.Key_G, Qt.MetaModifier),
        ("tab", "\t", Qt.Key_Tab, Qt.NoModifier),
    )]
    guards = [_cursor_guard(kind, *case) for case in (
        ("surrogate", "a🌍b", 2, "p"),
        ("combining", "e\u0301b", 1, "p"),
        ("glyph", "👩\u200d🎨b", 2, "p"),
        ("join_left", "A", 1, "\u0301"),
        ("join_right", "🎨", 0, "👩\u200d"),
    )]
    faults = [_delivery_fault(kind, mode) for mode in ("press_error", "release_error", "release_swallowed")]
    return dict(trials=trials, controls=controls, cold=ambiguous, denied=denied, reentry=_reentry(kind),
                keyboard=keyboard, shortcuts=_shortcuts(kind), deliveryFaults=faults, cursorGuards=guards)


def main():
    """仅运行专用离屏软件进程。不启动可见窗口、外部软件或系统输入。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("需要自建专用离屏进程")
    app = _Host([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and not app.allWindows(), "平台状态异常")
    results = {kind.__name__: _run(kind) for kind in (QTextEdit, QPlainTextEdit)}
    _check(not app.allWindows() and not app.allWidgets() and app.boundary is None, "测试宿主存在残留")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), results=results), allow_nan=False))


if __name__ == "__main__":
    main()
