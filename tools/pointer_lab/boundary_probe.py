"""用 Qt 原生历史、内存文档与序列化器检查哪些事务边界能在下一次动作前被识别。"""

from contextlib import closing
import json
import os

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QIODevice, QObject,
                            QSignalBlocker, QTimer, qVersion)
from PySide6.QtGui import (QGuiApplication, QTextCursor, QTextDocument, QTextDocumentWriter,
                           QUndoCommand, QUndoGroup, QUndoStack)
from shiboken6 import isValid

from .boundary import StackBoundary


def _check(ok, message):
    """不依赖 Python 断言开关。缺少正例或未能重现已知反例都不算通过。"""
    if not ok:
        raise RuntimeError(message)


def _tree(cmd):
    """只读取合成命令中可供框架外部检查的结构，不保留会失效的命令引用。"""
    return [cmd.text(), cmd.id(), cmd.isObsolete(), [_tree(cmd.child(i)) for i in range(cmd.childCount())]]


def _state(stack):
    """在两个采样点独立读取公开状态，包含保存点、重做能力和命令树。"""
    return dict(index=stack.index(), count=stack.count(), cleanIndex=stack.cleanIndex(),
                clean=stack.isClean(), undo=stack.canUndo(), redo=stack.canRedo(),
                active=stack.isActive(), undoText=stack.undoText(), redoText=stack.redoText(),
                tree=[_tree(stack.command(i)) for i in range(stack.count())])


def _signals(stack):
    """独立记录原生信号及其载荷，避免用观察器的内部结论作为验证依据。"""
    events = []
    for name in ("indexChanged", "cleanChanged", "canUndoChanged", "canRedoChanged",
                 "undoTextChanged", "redoTextChanged"):
        getattr(stack, name).connect(lambda value, key=name: events.append([key, value]))
    return events


def _destroy(obj):
    """仅投递指定测试对象自己的延迟销毁事件。"""
    obj.deleteLater()
    QGuiApplication.sendPostedEvents(obj, QEvent.DeferredDelete)
    _check(not isValid(obj), "对象未实际销毁")


class _Edit(QUndoCommand):
    """宿主的正文替换命令。回放使用真实 QTextDocument，观察器没有命令内部接口。"""

    def __init__(self, document, after, *, before=None):
        super().__init__("edit")
        self.document = document
        self.before = document.toPlainText() if before is None else before
        self.after = after

    def undo(self):
        """由原生栈调用，恢复命令之前的正文。"""
        self.document.setPlainText(self.before)

    def redo(self):
        """既兼容第一次入栈时已实时生效的正文，也兼容一般的重做。"""
        if self.document.toPlainText() != self.after:
            self.document.setPlainText(self.after)


def _document():
    """每一例重新创建独立文档。关闭文本内部历史，由共同的原生栈持有唯一历史。"""
    doc = QTextDocument("paper")
    doc.setUndoRedoEnabled(False)
    return doc, QUndoStack(doc)


def _macros():
    """对照空栈、已有命令及重做分支上的开放宏。检查内部结束是否有公开证据。"""
    rows = []
    for initial in ("empty", "saved", "redo"):
        doc, stack = _document()
        if initial != "empty":
            stack.push(_Edit(doc, "saved"))
            stack.setClean()
        if initial == "redo":
            stack.undo()
        signals = _signals(stack)
        with closing(StackBoundary(doc, stack)) as observer:
            before = _state(stack)
            token = observer.capture(allow_redo=True)
            _check(token and bool(observer.capture()) == (initial != "redo"), "初始分支判断错误")
            # 故意由测试宿主打开宏。观察器没有 beginMacro、endMacro 或 push 权限。
            stack.beginMacro("outer")
            outer = _state(stack)
            outer_signals = signals.copy()
            _check(outer["count"] > outer["index"] and not outer["redo"]
                   and not observer.capture(allow_redo=True) and not observer.unchanged(token),
                   "开放空宏被当作可提交的栈")
            signals.clear()
            stack.beginMacro("inner")
            nested = _state(stack)
            _check(nested["tree"] != outer["tree"] and not observer.capture(allow_redo=True),
                   "嵌套空宏没有被拒绝")
            stack.endMacro()
            inner_done = _state(stack)
            _check(inner_done == nested and not signals and not observer.capture(allow_redo=True),
                   "内部空宏结束时的可见证据已改变")
            stack.beginMacro("inner edit")
            stack.push(_Edit(doc, "in macro"))
            open_with_edit = _state(stack)
            stack.endMacro()
            _check(doc.toPlainText() == "in macro" and open_with_edit == _state(stack)
                   and not signals and not observer.capture(allow_redo=True), "嵌套子命令边界判断异常")
            inner_signals = signals.copy()
            stack.endMacro()
            closed = _state(stack)
            _check(observer.capture() and closed["index"] == before["index"]+1
                   and closed["count"] == closed["index"] and not observer.unchanged(token),
                   "宏闭合后未作为一笔正常历史")
            stack.undo()
            _check(doc.toPlainText() == ("saved" if initial == "saved" else "paper"), "撤销越过宏边界")
            rows.append(dict(initial=initial, before=before, outer=outer, outerSignals=outer_signals,
                             innerOpen=nested, innerClosed=inner_done, innerSignals=inner_signals,
                             withEdit=open_with_edit, closed=closed))
    controls = []
    for macro in (False, True):
        doc, stack = _document()
        events = _signals(stack)
        if macro:
            stack.beginMacro("marker")
            stack.endMacro()
        else:
            stack.push(QUndoCommand("marker"))
        with closing(StackBoundary(doc, stack)) as late:
            _check(late.capture() and doc.toPlainText() == "paper", "闭合空命令对照异常")
            controls.append(dict(macro=macro, state=_state(stack), signals=events))
    _check(controls[0]["state"] == controls[1]["state"] and controls[0]["signals"] != controls[1]["signals"],
           "空宏和同名空命令的识别边界变化")
    return dict(open=rows, closedEmpty=controls)


def _save(mode):
    """区分写出字节、历史保存点和文本修改标志。实际输出写入专用内存缓冲区。"""
    doc, stack = _document()
    stack.push(_Edit(doc, "saved"))
    if mode not in ("dirty", "reset"):
        stack.setClean()
    cursor = QTextCursor(doc)
    cursor.movePosition(QTextCursor.End)
    cursor.insertText(" draft")
    memory = QByteArray()
    output = QBuffer(memory)
    sink, changes, signals = [], [], _signals(stack)
    output.bytesWritten.connect(lambda n: sink.append(n))
    doc.modificationChanged.connect(lambda dirty: changes.append(["modified", dirty]))
    doc.contentsChanged.connect(lambda: changes.append(["contents"]))
    completed = []

    def save():
        """测试宿主模拟手动保存或定时自动保存，两者经过同一 Qt 写出路径。"""
        opened = output.open(QIODevice.WriteOnly)
        written = opened and QTextDocumentWriter(output, b"plaintext").write(doc)
        if output.isOpen():
            output.close()
        completed.append(written)
        if mode != "autosave":
            stack.setClean()
        if mode == "document":
            doc.setModified(False)

    with closing(StackBoundary(doc, stack)) as observer:
        token = observer.capture()
        before = _state(stack)
        if mode in ("autosave", "timed_clean"):
            QTimer.singleShot(0, save)
        elif mode == "reset":
            stack.resetClean()
        elif mode != "idle":
            save()
        # 计时器与缓冲区 bytesWritten 均可能排队。离屏进程不创建任何窗口。
        for _ in range(3):
            QGuiApplication.processEvents()
        payload = bytes(memory)
        serialized = mode not in ("idle", "reset")
        _check(completed == ([True] if serialized else []) and sum(sink) == len(payload)
               and payload == (b"saved draft" if serialized else b""), "未收到预期序列化字节")
        same = observer.unchanged(token)
        _check(same == (mode not in ("dirty", "reset")), "保存点可见范围变化")
        _check(bool(changes) == (mode == "document") and bool(signals) == (mode == "dirty"),
               "保存标志与实际文稿通知范围变化")
        result = dict(mode=mode, before=before, after=_state(stack), stackSignals=signals.copy(),
                      documentSignals=changes.copy(), sinkBytes=sink, text=payload.decode(), unchanged=same)
        if mode == "clean":
            # 真实反例。先写出了中间状态，最终入栈时仍以整笔动作之前的内容为撤销点。
            cursor.insertText(" final")
            stack.push(_Edit(doc, "saved draft final", before="saved"))
            stack.undo()
            result["afterUndo"] = dict(clean=stack.isClean(), text=doc.toPlainText())
            _check(stack.isClean() and doc.toPlainText() == "saved" and doc.toPlainText().encode() != payload,
                   "无法重现保存半笔作品后的错误干净状态")
        return result


def _saves():
    """同点保存、定时保存和不保存，在只观察历史和文档时可能完全相同。"""
    rows = {mode: _save(mode) for mode in
            ("idle", "dirty", "reset", "clean", "autosave", "timed_clean", "document")}
    for key in ("before", "after", "stackSignals", "documentSignals", "unchanged"):
        _check(all(rows[mode][key] == rows["idle"][key] for mode in ("clean", "autosave", "timed_clean")),
               "文档或历史可能提供了新的保存证据")
    return rows


def _deferred():
    """正对照。宿主明确持有一笔尚未结束的事务，自动保存请求等到命令提交并核验后再执行。"""
    doc, stack = _document()
    stack.push(_Edit(doc, "saved"))
    stack.setClean()
    cursor = QTextCursor(doc)
    cursor.movePosition(QTextCursor.End)
    cursor.insertText(" draft")
    pending = []
    requests = []
    memory = QByteArray()
    with closing(StackBoundary(doc, stack)) as observer:
        start = observer.capture()
        editing = True

        def request():
            """编辑中的保存只登记为待处理。事务状态属于宿主，不从 clean 标志猜测。"""
            requests.append(dict(editing=editing, clean=stack.isClean(), text=doc.toPlainText()))
            if editing:
                pending.append(True)
                return
            ticket = observer.capture()
            buf = QBuffer(memory)
            _check(ticket and buf.open(QIODevice.WriteOnly)
                   and QTextDocumentWriter(buf, b"plaintext").write(doc), "待处理保存写出失败")
            _check(observer.unchanged(ticket) and bytes(memory) == doc.toPlainText().encode(),
                   "写出期间历史或文稿发生改变")
            stack.setClean()

        QTimer.singleShot(0, request)
        QGuiApplication.processEvents()
        _check(pending == [True] and not bytes(memory) and observer.unchanged(start),
               "测试宿主未能延迟半笔保存")
        cursor.insertText(" final")
        stack.push(_Edit(doc, "saved draft final", before="saved"))
        _check(not observer.unchanged(start) and not stack.isClean() and stack.index() == 2
               and doc.toPlainText() == "saved draft final", "整笔动作尚未提交")
        editing = False
        if pending.pop():
            request()
        _check(stack.isClean() and bytes(memory) == b"saved draft final", "未保存最新完整版本")
        stack.undo()
        undone = dict(clean=stack.isClean(), text=doc.toPlainText())
        stack.redo()
        redone = dict(clean=stack.isClean(), text=doc.toPlainText())
        _check(undone == dict(clean=False, text="saved") and redone == dict(clean=True, text=bytes(memory).decode()),
               "保存点与实际序列化版本不一致")
        return dict(requests=requests, saved=bytes(memory).decode(), undo=undone, redo=redone)


def _groups():
    """文档和栈本身不变，对比只观察栈与订阅明确的活动文档组。"""
    doc, a = _document()
    other, b = _document()
    group = QUndoGroup()
    group.addStack(a)
    group.addStack(b)
    group.setActiveStack(a)
    events, route = _signals(a), []
    group.activeStackChanged.connect(lambda current: route.append("A" if current is a else "B" if current is b else None))
    with (closing(StackBoundary(doc, a, group)) as known,
          closing(StackBoundary(doc, a)) as local,
          closing(StackBoundary(other, b, group)) as inactive):
        bound, blind = known.capture(), local.capture()
        _check(bound and blind and not inactive.capture(), "非活动文档未被排除")
        initial = _state(a)
        group.setActiveStack(b)
        away = _state(a)
        _check(not known.capture() and not local.capture() and inactive.capture(), "切换期间栈误获准")
        group.setActiveStack(a)
        returned = _state(a)
        _check(initial == returned and not events and route == ["B", "A"] and local.unchanged(blind)
               and not known.unchanged(bound) and known.route_revision == 2, "活动组切回未失效")
        result = dict(before=initial, away=away, returned=returned, activeSignals=route.copy(),
                      stackSignals=events.copy(), stackOnlyUnchanged=local.unchanged(blind),
                      withGroupUnchanged=known.unchanged(bound))
        token = known.capture()
        with QSignalBlocker(group):
            group.setActiveStack(b)
            _check(group.activeStack() is b and not known.capture(), "未识别组信号阻断")
            group.setActiveStack(a)
        result["blockedSwitchUnchanged"] = known.unchanged(token)
        _check(result["blockedSwitchUnchanged"] and route == ["B", "A"], "静默切回的可见证据变化")
        token = known.capture()
        group.removeStack(a)
        _check(a.isActive() and local.capture() and not known.capture(), "已移出组的栈身份错误")
        group.addStack(a)
        group.setActiveStack(a)
        _check(not known.unchanged(token) and known.capture(), "移组后旧凭据复活")
        result["membershipSignals"] = route[2:]
        _destroy(group)
        _check(not known.capture() and a.isActive() and local.capture(), "销毁组后错误回退到无组判断")
        result["afterGroupDestroyed"] = dict(stackActive=a.isActive(), groupedReady=bool(known.capture()))
    return result


def _playback(mode):
    """在真实正文变化的同步回调中采样，再与历史调用返回时的状态比较。"""
    doc, stack = _document()
    if mode != "push":
        stack.push(_Edit(doc, "first"))
    if mode == "redo":
        stack.undo()
    elif mode == "jump":
        stack.push(_Edit(doc, "second"))
    signals, inside = _signals(stack), []
    with closing(StackBoundary(doc, stack)) as observer:
        token = observer.capture(allow_redo=True)
        before = _state(stack)

        def changed():
            """模拟宿主监听者，只读采样。禁止在正在运行的原生命令内重入栈。"""
            inside.append(dict(text=doc.toPlainText(), state=_state(stack), signals=signals.copy(),
                               unchanged=observer.unchanged(token)))

        doc.contentsChanged.connect(changed)
        if mode == "push":
            stack.push(_Edit(doc, "first"))
        elif mode == "undo":
            stack.undo()
        elif mode == "redo":
            stack.redo()
        elif mode == "jump":
            stack.setIndex(0)
        else:
            doc.setPlainText("paper")
        doc.contentsChanged.disconnect(changed)
        untouched = observer.unchanged(token)
        _check(inside and all(item["state"] == before and not item["signals"] and item["unchanged"]
                             for item in inside), "命令执行期出现更早的原生栈通知")
        _check([item["text"] for item in inside] == {
            "push": ["first"], "undo": ["paper"], "redo": ["first"],
            "jump": ["first", "paper"], "direct": ["paper"]}[mode], "正文变化轨迹不符")
        _check(untouched == (mode == "direct") and bool(signals) != untouched, "回放后未核实历史变化")
        return dict(before=before, during=inside, after=_state(stack), signals=signals, unchanged=untouched)


def _history():
    """验证同形恢复、正常回放与暂时屏蔽信号这三种不同条件。"""
    rows = {mode: _playback(mode) for mode in ("push", "undo", "redo", "jump", "direct")}
    _check(rows["undo"]["during"] == rows["direct"]["during"], "直接改文与撤销的同步证据已经可分")
    doc, stack = _document()
    stack.push(_Edit(doc, "first"))
    with closing(StackBoundary(doc, stack)) as observer:
        before = _state(stack)
        for blocked in (False, True):
            signals = _signals(stack)
            changes = []
            listener = doc.contentsChanged.connect(lambda: changes.append(doc.toPlainText()))
            token = observer.capture()
            if blocked:
                with QSignalBlocker(stack):
                    _check(not observer.capture(), "信号屏蔽期间仍可取样")
                    stack.undo()
                    stack.redo()
            else:
                stack.undo()
                stack.redo()
            QObject.disconnect(listener)
            _check(changes == ["paper", "first"] and before == _state(stack)
                   and observer.unchanged(token) == blocked and bool(signals) != blocked,
                   "往返恢复条件不符")
            rows["blockedRoundTrip" if blocked else "roundTrip"] = dict(
                document=changes, stackSignals=signals.copy(), unchanged=observer.unchanged(token))
    return rows


def _rebuild():
    """同一个栈清空重建、同一个对象移出又移回、同形异栈及观察器重新绑定。"""
    doc, stack = _document()
    stack.push(QUndoCommand("marker"))
    shape = _state(stack)
    result = dict(shape=shape)
    with closing(StackBoundary(doc, stack)) as original:
        ticket = original.capture()
        stack.clear()
        stack.push(QUndoCommand("marker"))
        result["clearRebuild"] = dict(unchanged=original.unchanged(ticket), revision=original.revision)
        _check(_state(stack) == shape and not result["clearRebuild"]["unchanged"] and not original.route_revision,
               "原栈清空重建后旧票仍有效")
        ticket = original.capture()
        stack.setParent(None)
        _check(not original.capture(), "栈已移出")
        stack.setParent(doc)
        result["reparent"] = dict(unchanged=original.unchanged(ticket), routeRevision=original.route_revision)
        _check(not result["reparent"]["unchanged"] and original.capture() and original.route_revision == 1,
               "移出期间的历史归属不可证")
        duplicate = QUndoStack(doc)
        result["multipleReady"] = bool(original.capture())
        _check(not result["multipleReady"], "同一作用域存在两份历史")
        _destroy(duplicate)
        ticket = original.capture()
        _destroy(stack)
        replacement = QUndoStack(doc)
        replacement.push(QUndoCommand("marker"))
        _check(ticket and _state(replacement) == shape and not original.capture(), "重建栈被误认为原栈")
        with closing(StackBoundary(doc, replacement)) as fresh:
            result["replacement"] = dict(shape=_state(replacement), staleAccepted=fresh.unchanged(ticket))
            _check(fresh.capture() and not result["replacement"]["staleAccepted"], "旧栈的凭据可用于另一栈")
            previous = fresh.capture()
            revision = fresh.revision
        with closing(StackBoundary(doc, replacement)) as again:
            result["rebindStaleAccepted"] = again.unchanged(previous)
            _check(again.capture() and not result["rebindStaleAccepted"], "观察器重建后接受了旧票")
            replacement.undo()
            result["revisionsAfterUndo"] = dict(closed=fresh.revision, rebound=again.revision)
            _check(again.revision > 0 and fresh.revision == revision and not fresh.unchanged(previous),
                   "关闭后仍然监听宿主")
        _destroy(doc)
        _check(not isValid(replacement) and not original.capture(), "文档销毁后原观察器仍可取样")
        return result


def main():
    """仅在独立的软件离屏进程运行，标准输出一份可独立复核的合成记录。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("需要独立的离屏软件进程")
    app = QGuiApplication([])
    _check(app.platformName() == "offscreen" and not app.allWindows(), "平台不符")
    data = dict(qt=qVersion(), platform=app.platformName(), macros=_macros(), saves=_saves(), deferred=_deferred(),
                documents=_groups(), playback=_history(), rebuild=_rebuild())
    _check(not app.allWindows(), "专用进程意外创建窗口")
    print(json.dumps(data, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
