"""专用离屏原生文本实验。宿主收按键、分组、保存，旁观者只持有根部件，验收方独立重读结果。"""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QFile, QIODevice, QObject,
                            QSaveFile, QSignalBlocker, QTimer, Qt, qVersion)
from PySide6.QtGui import QKeyEvent, QTextDocumentFragment, QTextDocumentWriter
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit, QWidget
from shiboken6 import isValid

from .native_receipt import NativeReceipt


_TMP = Path(__file__).resolve().parents[2] / "build" / "tmp"


def _check(ok, reason):
    """即使关闭断言，任一验收条件或关键反例不成立都令进程失败。"""
    if not ok:
        raise RuntimeError(reason)


def _key(view, text="", code=0, modifiers=Qt.NoModifier):
    """只向未显示的自建控件派发原生按键事件，不经过系统或剪贴板。"""
    _check(not view.isVisible() and view.window().windowHandle() is None, "控件意外显示")
    for phase in (QEvent.KeyPress, QEvent.KeyRelease):
        QApplication.sendEvent(view, QKeyEvent(phase, code, modifiers, text))


def _ctrl(view, key):
    """由控件自身解释全选、撤销、重做快捷键。"""
    _key(view, code=key, modifiers=Qt.ControlModifier)


def _enter(view):
    """由编辑器创建原生段落。"""
    _key(view, "\r", Qt.Key_Return)


def _destroy(root):
    """只销毁本用例的私有控件树。"""
    root.deleteLater()
    QApplication.sendPostedEvents(root, QEvent.DeferredDelete)
    _check(not isValid(root), "未释放根部件")


@contextmanager
def _session(kind, *, cold=False):
    """两个未显示的普通控件共享原始文档。测试宿主只把根部件交给观察器。"""
    root = QWidget()
    root.setAttribute(Qt.WA_DontShowOnScreen)
    a, b = kind(root), kind(root)
    b.setDocument(a.document())
    if cold:
        _key(a, "prior")
    witness = NativeReceipt(root)
    try:
        yield root, a, b, witness
    finally:
        witness.close()
        if isValid(root):
            _check(not root.isVisible() and root.windowHandle() is None, "测试意外生成了平台窗口")
            _destroy(root)


def _read(witness, action):
    """先结束外层宿主调用再取观察报告，不把按键和验收真值传给观察器。"""
    ticket = witness.capture()
    _check(ticket and witness.capture() is None, "不能重复开始一次观察")
    _check(witness.finish(object()) is None, "错误凭据结束了观察")
    action()
    report = witness.finish(ticket)
    _check(report and witness.finish(ticket) is None, "结果未生成或凭据可重复使用")
    return report


def _step(witness, view, action, evidence, expected):
    """独立核对实际原文码元、当前栈和视图；通知类别只作为另一项被测输出。"""
    report = _read(witness, action)
    doc = view.document()
    after = report["after"]
    _check(report["evidence"] == evidence and after, f"观察类别不符 {report}")
    actual = doc.toRawText()
    _check(actual == expected and after["digest"] == sha256(actual.encode("utf-16-le")).hexdigest()
           and after["units"] == doc.characterCount()-1 and after["canUndo"] == doc.isUndoAvailable()
           and after["canRedo"] == doc.isRedoAvailable() and after["modified"] == doc.isModified()
           and after["undo"] == doc.availableUndoSteps() and after["redo"] == doc.availableRedoSteps(),
           "正文、步骤或可用性与实际文档不符")
    return dict(report=report, actual=actual)


def _compare(undo, redo, *, independent):
    """独立检查观察器对两次实际回放的局部判断。重做恢复不代表撤销只涉及刚才一步。"""
    _check(undo["report"]["compared"] == dict(target="before", raw=independent, undo=independent)
           and redo["report"]["compared"] == dict(target="after", raw=True, undo=True),
           "连续观察的回放终点判定不符")


def _typing(kind, split):
    """比较同一视图和两个视图的相邻输入，后续原生撤销确定实际合并范围。"""
    with _session(kind) as (_, a, b, watch):
        other = b if split else a
        first = _step(watch, a, lambda: _key(a, "A"), "notice", "A")
        second = _step(watch, b, lambda: _key(other, "b"), "content_only", "Ab")
        undo = _step(watch, a, lambda: _ctrl(a, Qt.Key_Z), "steps_down", "")
        redo = _step(watch, b, lambda: _ctrl(b, Qt.Key_Y), "steps_up", "Ab")
        _compare(undo, redo, independent=False)
        _check(first["report"]["after"]["undo"] == second["report"]["after"]["undo"] == 1
               and undo["report"]["after"]["canRedo"] and undo["report"]["after"]["redo"] == 0,
               "原生合并或重做步骤语义变化")
        return dict(first=first, second=second, undo=undo, redo=redo)


def _block(view, operation, *, join=False):
    """宿主只借用原生光标的编辑分组，所有正文变更仍由控件按键处理。"""
    cursor = view.textCursor()
    if join:
        cursor.joinPreviousEditBlock()
    else:
        cursor.beginEditBlock()
    try:
        operation()
    finally:
        cursor.endEditBlock()


def _grouped(kind, join):
    """构造通知完全相同但后续真实撤销范围不同的两份作品。"""
    with _session(kind) as (_, a, b, watch):
        first = _step(watch, a, lambda: _block(a, lambda: _key(a, "AB")), "notice", "AB")
        second = _step(watch, b, lambda: _block(b, lambda: _enter(b), join=join), "notice", "AB\u2029")
        _check(second["report"]["before"]["undo"] == 1 and second["report"]["after"]["undo"] == 2
               and second["report"]["events"].count(("added",)) == 1, "未得到预期的两次通知")
        html = sha256(a.document().toHtml().encode()).hexdigest()
        undo = _step(watch, a, lambda: _ctrl(a, Qt.Key_Z), "steps_down", "" if join else "AB")
        redo = _step(watch, b, lambda: _ctrl(b, Qt.Key_Y), "steps_up", "AB\u2029")
        _compare(undo, redo, independent=not join)
        _check(redo["report"]["after"]["undo"] == 2 and not b.document().isRedoAvailable(),
               "重做未完整恢复")
        return dict(first=first, second=second, html=html, undo=undo, redo=redo)


def _replace(kind):
    """全选覆盖、同值替换和分支。包含段落、汉字和辅助平面字符。"""
    with _session(kind, cold=True) as (_, a, b, watch):
        initial = _step(watch, a, lambda: _ctrl(a, Qt.Key_A), "silent", "prior")
        _check(a.textCursor().selectedText() == "prior" and not initial["report"]["observedBaseline"],
               "冷接入或原生全选失败")
        same = _step(watch, a, lambda: _key(a, "prior"), "notice", "prior")
        _check(same["report"]["before"]["digest"] == same["report"]["after"]["digest"],
               "未产生同值替换")
        _enter(a)
        _key(a, "图🌍")
        prior = "prior\u2029图🌍"
        _ctrl(b, Qt.Key_A)
        change = _step(watch, b, lambda: _key(b, "新"), "notice", "新")
        delta = change["report"]["after"]["undo"]-change["report"]["before"]["undo"]
        _check(delta > 1 and change["report"]["events"].count(("added",)) == 1
               and ("range", 0, 9, 1) in change["report"]["events"], "多步替换未被准确观察")
        undo = _step(watch, a, lambda: _ctrl(a, Qt.Key_Z), "steps_down", prior)
        redo = _step(watch, b, lambda: _ctrl(b, Qt.Key_Y), "steps_up", "新")
        _compare(undo, redo, independent=True)
        _ctrl(b, Qt.Key_Z)
        _check(b.document().toRawText() == prior and b.document().isRedoAvailable(), "重做分支缺失")
        _ctrl(a, Qt.Key_A)
        branch = _step(watch, a, lambda: _key(a, "branch"), "notice", "branch")
        _check(not a.document().isRedoAvailable(), "产生了意外重做分支")
        watch.close()
        _ctrl(a, Qt.Key_Z)
        _check(a.document().toRawText() == prior, "解绑破坏了原生撤销")
        _ctrl(a, Qt.Key_Y)
        _check(b.document().toRawText() == "branch", "解绑破坏了原生重做")
        return dict(cold=initial, same=same, change=change, delta=delta, undo=undo, redo=redo, branch=branch)


def _gap(kind):
    """宿主在两次观察之间自行往返。上次报告及其凭据都不能替代连续见证。"""
    with _session(kind) as (_, a, b, watch):
        _step(watch, a, lambda: _key(a, "A"), "notice", "A")
        _ctrl(b, Qt.Key_Z)
        _ctrl(b, Qt.Key_Y)
        undo = _step(watch, a, lambda: _ctrl(a, Qt.Key_Z), "steps_down", "")
        _check(undo["report"]["compared"] is None, "跨越未观察的回放间隙仍给出比较")
        return undo


def _quiet(kind):
    """连接始终存在也不保证收到过每一步变化。比较完全静默与修改标志短暂往返。"""
    with _session(kind) as (_, a, _, watch):
        _key(a, "A")
        doc = a.document()
        actual = [doc.isModified()]

        def toggle():
            """仅由测试宿主暂时屏蔽文档通知。"""
            with QSignalBlocker(doc):
                for state in (False, True):
                    doc.setModified(state)
                    actual.append(doc.isModified())

        idle = _read(watch, lambda: None)
        observed = _read(watch, toggle)
        _check(actual == [True, False, True] and idle == observed and observed["evidence"] == "silent",
               "静默改变修改标志的反例变化")
        return dict(actual=actual, report=observed)


def _loss(kind, case):
    """主动破坏观察链路。即使另接同名回调或仍有其它视图，丢失的连接也不能冒充存活。"""
    with _session(kind) as (root, a, b, watch):
        doc = a.document()
        _key(a, "A")
        ticket = watch.capture()
        _check(ticket, "负对照没有建立观察")
        if case == "missing":
            _check(QObject.disconnect(watch._links["added"]), "未能移除独立见证")
            doc.undoCommandAdded.connect(lambda: None)
            _enter(b)
        elif case == "blocked_document":
            with QSignalBlocker(doc):
                _key(a, "B")
        elif case == "blocked_view":
            with QSignalBlocker(b):
                _key(a, "B")
        elif case == "other_view":
            other = kind(root)
            other.setDocument(doc)
        elif case == "history_reset":
            doc.clearUndoRedoStacks()
        elif case == "open_block":
            cursor = a.textCursor()
            cursor.beginEditBlock()
            _key(b, "B")
        elif case == "many":
            for _ in range(20):
                _key(a, "B")
        elif case == "destroyed":
            _destroy(root)
        else:
            raise ValueError(case)
        result = watch.finish(ticket)
        _check(result["evidence"] == "unknown" and watch.capture() is None, "失联后仍给出可确认结果")
        if case == "open_block":
            cursor.endEditBlock()
        if case == "destroyed":
            _check(not isValid(doc), "销毁对照仍在持有原生文档")
        else:
            expected = {"missing": "A\u2029", "history_reset": "A", "other_view": "A",
                        "many": "A"+"B"*20}.get(case, "AB")
            _check(doc.toRawText() == expected, "观察失败时不应回滚宿主内容")
            if case == "history_reset":
                _check(not doc.isUndoAvailable(), "宿主历史未重置")
        return dict(case=case, evidence=result["evidence"], events=len(result["events"]),
                    observedAfter=result["after"] is not None)


def _ambiguous(kind):
    """只传根部件时，两份不同的文档即使内容相同也不能随意选择。"""
    root = QWidget()
    a, b = kind(root), kind(root)
    try:
        _key(a, "same")
        _key(b, "same")
        _check(a.document() is not b.document() and a.toPlainText() == b.toPlainText(), "未形成文档歧义")
        try:
            observer = NativeReceipt(root)
        except ValueError:
            return "refused"
        observer.close()
        raise RuntimeError("不同文档被错误绑定")
    finally:
        _destroy(root)


@contextmanager
def _file():
    """每次只管理 build/tmp 下由本探针独占创建的一个临时文件。"""
    with NamedTemporaryFile(dir=_TMP, prefix="qt-receipt-", suffix=".tmp", delete=False) as holder:
        path = Path(holder.name)
    try:
        yield str(path)
    finally:
        _check(path.parent == _TMP and not path.is_symlink() and QFile.remove(str(path))
               and not path.exists(), "专用临时文件未能清理")


def _serialize(doc, fmt):
    """Qt 写出器会自行关闭设备，先写入内存，再将同一批字节送交原生原子保存。"""
    data = QByteArray()
    buf = QBuffer(data)
    _check(buf.open(QIODevice.WriteOnly) and QTextDocumentWriter(buf, fmt).write(doc),
           "Qt 文档序列化失败")
    if buf.isOpen():
        buf.close()
    return bytes(data)


def _stage(path, doc, fmt, *, cancel=False):
    """保存与主动取消使用完全相同的暂存路径。禁用直接覆盖回退。"""
    data = _serialize(doc, fmt)
    target = QSaveFile(path)
    target.setDirectWriteFallback(False)
    _check(target.open(QIODevice.WriteOnly) and target.write(data) == len(data), "未完整写入暂存区")
    if cancel:
        target.cancelWriting()
    committed = target.commit()
    _check(committed != cancel, "实际提交结果不符合本次测试")
    return data, committed


def _reload(path, fmt):
    """另开只读文件并用 Qt 解析实际落盘内容，不使用 Writer 返回值推断保存结果。"""
    handle = QFile(path)
    _check(handle.open(QIODevice.ReadOnly), "未能重新打开独立文件")
    try:
        data = bytes(handle.readAll())
    finally:
        handle.close()
    parser = QTextDocumentFragment.fromHtml if fmt == b"HTML" else QTextDocumentFragment.fromPlainText
    raw = parser(data.decode("utf-8")).toRawText()
    return data, raw


def _persistence(kind, fmt):
    """比较定时写出、未写出、取消写出和只改变修改标志。旁观者不接收输出句柄或路径。"""
    with _session(kind) as (_, a, b, watch), _file() as path:
        doc = a.document()
        _key(a, "Orbit 🌍")
        _enter(a)
        _key(b, "图纸")
        old = "Orbit 🌍\u2029图纸"
        _check(doc.toRawText() == old, "原生输入未形成待保存正文")
        idle = _read(watch, lambda: None)
        stored = []

        def timed():
            """由专用事件循环调度宿主保存。回调只操作本例内存文档和唯一测试文件。"""
            QTimer.singleShot(0, lambda: stored.append(_stage(path, doc, fmt)))
            QApplication.processEvents()

        silent = _read(watch, timed)
        first, loaded = _reload(path, fmt)
        _check(silent == idle and silent["evidence"] == "silent" and stored == [(first, True)]
               and loaded == old and doc.isModified(), "自动保存的观察与重载对照变化")
        _key(b, "!")
        new = old+"!"
        _check(doc.toRawText() == new, "未形成下一版正文")
        no_write = _read(watch, lambda: None)
        attempt = _read(watch, lambda: stored.append(_stage(path, doc, fmt, cancel=True)))
        previous, still = _reload(path, fmt)
        _check(attempt == no_write and attempt["evidence"] == "silent"
               and not stored[-1][1] and stored[-1][0] != first
               and previous == first and still == old, "取消写出污染了原文件")
        mark = _read(watch, lambda: doc.setModified(False))
        _check(mark["evidence"] == "marker" and not doc.isModified() and _reload(path, fmt)[1] != new,
               "未重现仅改变保存标志的反例")
        final = _read(watch, lambda: stored.append(_stage(path, doc, fmt)))
        last, content = _reload(path, fmt)
        _check(final["evidence"] == "silent" and stored[-1] == (last, True) and content == new,
               "最新版本实际内容未恢复")
        return dict(format=fmt.decode(), idle=idle, autosave=silent, cancel=attempt,
                    markOnly=mark, explicit=final, committed=[entry[1] for entry in stored],
                    staged=[sha256(data).hexdigest() for data, _ in stored],
                    reloaded=[sha256(data).hexdigest() for data in (first, previous, last)],
                    actual=[loaded, still, content])


def _space(kind):
    """保留不换行空格的反例。普通文本比较相同，原始码元重载结果不同。"""
    with _session(kind) as (_, a, _, watch), _file() as path:
        _key(a, "A\u00a0B")
        doc = a.document()
        rows = []
        for fmt in (b"plaintext", b"HTML"):
            event = _read(watch, lambda: _stage(path, doc, fmt))
            data, actual = _reload(path, fmt)
            normal = QTextDocumentFragment.fromPlainText(actual).toPlainText()
            _check(data and event["evidence"] == "silent" and normal == doc.toPlainText()
                   and (actual == doc.toRawText()) == (fmt == b"HTML"), "不换行空格转换边界改变")
            rows.append(dict(format=fmt.decode(), raw=actual, normalized=normal, exact=actual == doc.toRawText()))
        return dict(source=doc.toRawText(), reload=rows)


def _trial(kind):
    """按两个原生控件各自重建全部正反对照。"""
    solo, shared = _typing(kind, False), _typing(kind, True)
    _check(solo == shared, "文档通知已能区分两路同位置键入")
    separate, joined = _grouped(kind, False), _grouped(kind, True)
    _check(all(separate[k] == joined[k] for k in ("first", "second", "html"))
           and separate["undo"]["actual"] != joined["undo"]["actual"],
           "相同观测对应不同撤销范围的反例已改变")
    failures = [_loss(kind, case) for case in ("missing", "blocked_document", "blocked_view", "open_block",
                                              "other_view", "many", "history_reset", "destroyed")]
    return dict(typing=dict(solo=solo, shared=shared), blocks=dict(separate=separate, joined=joined),
                replace=_replace(kind), gap=_gap(kind), quiet=_quiet(kind),
                losses=failures, ambiguity=_ambiguous(kind),
                persistence=[_persistence(kind, fmt) for fmt in (b"plaintext", b"HTML")],
                space=_space(kind))


def main():
    """独立专用进程。临时文件限定在当前工作树的 build/tmp，标准输出仅含合成证据。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if (QApplication.instance() or any(os.environ.get(k) != v for k, v in required.items())
            or not _TMP.is_dir() or _TMP.resolve() != _TMP
            or any(Path(os.environ.get(k, "")).resolve() != _TMP for k in ("TEMP", "TMP"))):
        raise RuntimeError("需要专用离屏软件进程及工程 build/tmp")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and not app.allWindows(), "应用环境不符合离屏要求")
    results = {kind.__name__: _trial(kind) for kind in (QTextEdit, QPlainTextEdit)}
    _check(not app.allWindows() and not app.allWidgets(), "存在残留窗口或控件")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), trials=results), allow_nan=False))


if __name__ == "__main__":
    main()
