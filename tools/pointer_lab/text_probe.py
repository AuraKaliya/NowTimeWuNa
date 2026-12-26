"""只对原样实例化的 Qt 文本控件做离屏实验。不接触用户窗口、系统光标或剪贴板。"""
from contextlib import contextmanager
from itertools import product
import json

from PySide6.QtCore import QEvent, qVersion
from PySide6.QtGui import QInputMethodEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit

from .graphics_probe import _offscreen
from .text_host import TextHost


def _check(ok, stage):
    """不把真实内容输出到日志，关闭断言也保留判据。"""
    if not ok:
        raise RuntimeError(stage)


@contextmanager
def _host(kind, before=True):
    """选择方向和字符串长度由测试控制。宿主不接收预期答案。"""
    editor = kind()
    editor.setPlainText("🍂 甲 | 草稿 | user" if before else "🍂 user | 草稿 | 甲")
    editor.resize(360, 180)
    editor.show()
    editor.setFocus()
    QApplication.processEvents()
    try:
        _check(QApplication.focusWidget() is editor, "缺少原生焦点")
        yield editor, editor.document(), TextHost(editor)
    finally:
        editor.close()
        editor.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _select(editor, word, mode="forward"):
    """仅用户通过控件设置可见选区。"""
    cursor = editor.document().find(word)
    _check(cursor.hasSelection(), "用户目标不存在")
    if mode == "backward":
        start = cursor.selectionStart()
        cursor.setPosition(cursor.selectionEnd())
        cursor.setPosition(start, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)


def _edit(kind, before, mode):
    """在同一文档中先准备第二路光标，再允许用户输入，最后执行与回退。"""
    with _host(kind, before) as (editor, doc, host):
        initial = editor.toPlainText()
        _select(editor, "user", mode)
        token = host.prepare(doc.find("草稿"))
        _check(token is not None, "没有创建第二路原生光标")
        if mode == "typing":
            QTest.keyClicks(editor, "fresh")
        prior = initial.replace("user", "fresh") if mode == "typing" else initial
        owner = editor.textCursor()
        original = owner.anchor(), owner.position(), owner.selectedText()
        _check(editor.toPlainText() == prior and original[2] == ("" if mode == "typing" else "user"),
               "用户输入未生效")
        commands = []
        doc.undoCommandAdded.connect(lambda: commands.append(doc.revision()))
        parts = ("新", "🌱\n", "文")
        after = prior.replace("草稿", "".join(parts))
        # 两个原始码元替换为五个。表情、换行和反向选区均按 UTF-16 位置验收。
        for op in ("write", "undo", "redo"):
            result = host.commit(token, parts) if op == "write" else host.replay(token, redo=op == "redo")
            _check(result == "verified" and len(commands) == 1, "未产生且仅产生一笔原生编辑")
            _check(editor.toPlainText() == (prior if op == "undo" else after), "整篇文稿不符")
            delta = 3 if before and op != "undo" else 0
            current = editor.textCursor()
            _check((current.anchor(), current.position(), current.selectedText())
                   == (original[0] + delta, original[1] + delta, original[2])
                   and QApplication.focusWidget() is editor, "用户选区、方向或焦点偏移")
        # 独立调用真实宿主撤销，核实不同来源的操作没有合成一笔。
        doc.undo()
        _check(editor.toPlainText() == prior, "宿主没有单独撤销第二路")
        if mode == "typing":
            doc.undo()
            _check(editor.toPlainText() == initial, "用户编辑丢失")


def _conflict(kind, case):
    """验证瞬时接管、同值重建、拒写边界以及撤销分支。"""
    with _host(kind) as (editor, doc, host):
        _select(editor, "user")
        token = host.prepare(doc.find("草稿"))
        _check(token is not None, "缺少冲突前置状态")
        if case == "transient":
            _select(editor, "草稿")
            _select(editor, "user")
        elif case == "same_text":
            doc.find("草稿").insertText("草稿")
        elif case == "hide":
            editor.hide()
            editor.show()
        elif case == "readonly":
            editor.setReadOnly(True)
        elif case == "disabled":
            editor.setUndoRedoEnabled(False)
        elif case == "cancel":
            _check(host.cancel(token), "未取消")
            current = host.prepare(doc.find("草稿"))
            _check(current is not None and not host.cancel(token), "旧取消误伤新任务")
        elif case == "redo":
            QTest.keyClicks(editor, "Z")
            editor.undo()
            _check(doc.isRedoAvailable(), "缺少原生重做分支")
        elif case == "outer":
            outer = doc.find("user")
            outer.beginEditBlock()
            outer.insertText("写作中")
        snapshot = editor.toPlainText()
        _check(host.commit(token, ("新稿",)) == "blocked" and editor.toPlainText() == snapshot, case)
        if case == "outer":
            outer.endEditBlock()
            doc.undo()
            _check("user" in editor.toPlainText() and "草稿" in editor.toPlainText(), "污染宿主事务")
        if case == "redo":
            _check(host.prepare(doc.find("草稿")) is None, "忽略原生重做分支")
            editor.redo()
            _check(editor.toPlainText() == snapshot.replace("user", "Z"), "用户重做被截断")
        if case == "cancel":
            _check(host.commit(current, ("复核",)) == "verified", "新凭据不能使用")


def _composing(kind):
    """预编辑独立于已提交正文，新增位移会让合成文本落在错误的位置。"""
    for replay in (False, True):
        with _host(kind) as (editor, doc, host):
            editor.moveCursor(QTextCursor.End)
            token = host.prepare(doc.find("草稿"))
            _check(token is not None, "缺少预编辑对照")
            if replay:
                _check(host.commit(token, ("一段较长的修改",)) == "verified", "预编辑前写入失败")
            before = editor.toPlainText(), editor.textCursor().position()
            QApplication.sendEvent(editor, QInputMethodEvent("pin", []))
            mark = editor.textCursor().block().layout()
            location = mark.preeditAreaPosition()
            _check(mark.preeditAreaText() == "pin" and location >= 0, "没有建立离屏预编辑")
            status = host.replay(token) if replay else host.commit(token, ("加长若干",))
            _check(status == "blocked" and mark.preeditAreaText() == "pin" and mark.preeditAreaPosition() == location
                   and (editor.toPlainText(), editor.textCursor().position()) == before, "预编辑串扰")
            QApplication.sendEvent(editor, QInputMethodEvent("", []))


def _shared(kind):
    """原生栈不区分来源。用户输入后不能越过用户编辑去撤销第二路。"""
    with _host(kind) as (editor, doc, host):
        _select(editor, "user")
        token = host.prepare(doc.find("草稿"))
        _check(host.commit(token, ("第二", "路")) == "verified", "共享历史前置错误")
        before = editor.toPlainText()
        QTest.keyClicks(editor, "mine")
        after = before.replace("user", "mine")
        _check(editor.toPlainText() == after and host.replay(token) == "blocked"
               and editor.toPlainText() == after, "误撤销用户编辑")
        editor.undo()
        _check(editor.toPlainText() == before and host.replay(token) == "blocked", "旧凭据复活")
        editor.redo()
        _check(editor.toPlainText() == after, "重做分支被覆盖")


def _linked(kind):
    """检查已绑定和未绑定的第二视图，另测写入后新出现的视图抢占回退范围。"""
    with _host(kind) as (editor, doc, strict):
        _select(editor, "user")
        old = strict.prepare(doc.find("草稿"))
        second = kind(editor.parentWidget())
        second.setDocument(doc)
        second.show()
        second.activateWindow()
        second.setFocus()
        QApplication.processEvents()
        try:
            _select(second, "草稿")
            _check(strict.commit(old, ("新",)) == "blocked" and strict.prepare(doc.find("草稿")) is None
                   and second.textCursor().selectedText() == "草稿", "未知视图的用户选区被改写")
            host = TextHost(editor, (second,))
            _check(host.prepare(doc.find("草稿")) is None, "第二视口已有选择仍能准备")
            _select(second, "甲")
            token = host.prepare(doc.find("草稿"))
            _check(token, "已登记的双视图不能准备")
            _select(second, "草稿")
            _select(second, "甲")
            _check(host.commit(token, ("失效",)) == "blocked", "短暂接管被忽略")
            token = host.prepare(doc.find("草稿"))
            _check(token and host.commit(token, ("并行", "编辑")) == "verified", "无关选区无法写入")
            _check(second.textCursor().selectedText() == "甲" and editor.textCursor().selectedText() == "user"
                   and QApplication.focusWidget() is second, "多视图选择或焦点串扰")
            _select(second, "并行编辑")
            _check(host.replay(token) == "blocked" and second.textCursor().selectedText() == "并行编辑",
                   "撤销影响另一视口")
        finally:
            second.close()
            second.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    with _host(kind) as (editor, doc, host):
        _select(editor, "user")
        token = host.prepare(doc.find("草稿"))
        _check(host.commit(token, ("成稿",)) == "verified", "回放测试前置条件失败")
        second = kind()
        second.setDocument(doc)
        try:
            _select(second, "成稿")
            _check(host.replay(token) == "blocked" and second.textCursor().selectedText() == "成稿",
                   "写入后增加的视口未保护")
        finally:
            second.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _orphan(kind):
    """共享文档先销毁时，残留视口的空光标不应污染下一份无关文档。"""
    with _host(kind) as (_, doc, host):
        other = kind()
        other.setDocument(doc)
        other.show()
        QApplication.processEvents()
        other.close()
    try:
        _check(other.textCursor().isNull() and not host._ready(), "仍能访问已关闭文档")
        with _host(kind) as (new, fresh, current):
            _select(new, "user")
            _check(current.prepare(fresh.find("草稿")), "残留视图误阻断新作品")
    finally:
        other.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _nested(kind):
    """负对照直接嵌套两份原生光标。QTextDocument 最外层事务合并两个来源。"""
    with _host(kind) as (editor, doc, _):
        start = editor.toPlainText()
        user, peer = doc.find("user"), doc.find("草稿")
        user.beginEditBlock()
        user.insertText("U")
        peer.beginEditBlock()
        peer.insertText("P")
        peer.endEditBlock()
        user.endEditBlock()
        _check(editor.toPlainText() == start.replace("user", "U").replace("草稿", "P"), "两端未写入")
        doc.undo()
        _check(editor.toPlainText() == start, "嵌套反例行为已改变，须复核")


def probe():
    """分列原生单笔回退和共享历史边界。"""
    app = _offscreen()
    app.setQuitOnLastWindowClosed(False)
    widgets = {}
    for kind in (QPlainTextEdit, QTextEdit):
        edits = 0
        for before, mode in product((False, True), ("forward", "backward", "typing")):
            _edit(kind, before, mode)
            edits += 1
        guards = ("transient", "same_text", "readonly", "disabled", "cancel", "redo", "outer", "hide")
        for case in guards:
            _conflict(kind, case)
        _shared(kind)
        _nested(kind)
        _linked(kind)
        _orphan(kind)
        _composing(kind)
        widgets[kind.__name__] = dict(edits=edits, guards=guards, shared_history=True, nested_merged=True, linked=True, preedit=True)
    return dict(platform=app.platformName(), qt=qVersion(), scale=app.devicePixelRatio(), widgets=widgets)


if __name__ == "__main__":
    print(json.dumps(probe()))
