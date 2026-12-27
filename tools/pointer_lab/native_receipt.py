"""离屏自建宿主的原生文本观察器。只接收根部件，不写正文、发送输入、回放或保存。"""

from hashlib import sha256
import os

from PySide6.QtCore import QObject, QThread
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit, QWidget
from shiboken6 import isValid


def _views(root):
    """只在所给根部件内找标准编辑器，允许多个视图共同编辑同一文档。"""
    widgets = [root, *root.findChildren(QWidget)]
    return tuple(obj for obj in widgets if isinstance(obj, (QPlainTextEdit, QTextEdit)))


def _state(doc):
    """只保留原始码元的临时副本和对外摘要。Qt 的文字范围按 UTF-16 码元计算。"""
    raw = doc.toRawText().encode("utf-16-le")
    return dict(revision=doc.revision(), units=len(raw)//2, digest=sha256(raw).hexdigest(),
                undo=doc.availableUndoSteps(), redo=doc.availableRedoSteps(),
                canUndo=doc.isUndoAvailable(), canRedo=doc.isRedoAvailable(), modified=doc.isModified()), raw


def _evidence(before, after, old, new, events, views):
    """只描述公开观察到的变化。通知和步骤增量均不推导出独立撤销边界。"""
    if not events and before == after:
        return "silent"
    if (events == [("modified", after["modified"])] and before["modified"] != after["modified"]
            and before | {"modified": after["modified"]} == after):
        return "marker"
    kinds = [e[0] for e in events]
    if (after["revision"] != before["revision"]+1 or kinds.count("range") != 1
            or kinds.count("changed") != 1 or kinds.count("added") > 1
            or any(kinds.count(f"view{i}") != 1 for i in range(views))):
        return "unknown"
    for key in ("modified", "canUndo", "canRedo"):
        expect = [] if before[key] == after[key] else [(key, after[key])]
        if [e for e in events if e[0] == key] != expect:
            return "unknown"
    _, pos, removed, inserted = events[kinds.index("range")]
    # 一次替换之外的码元必须完全相同。这里没有把不同空格或分隔符归一化。
    if (min(pos, removed, inserted) < 0 or not (removed or inserted)
            or pos+removed > before["units"] or pos+inserted > after["units"]
            or old[:2*pos] != new[:2*pos] or old[2*(pos+removed):] != new[2*(pos+inserted):]):
        return "unknown"
    delta = after["undo"]-before["undo"]
    if "added" in kinds:
        return "notice" if delta >= 0 and after["canUndo"] and not after["canRedo"] else "unknown"
    if delta < 0 and after["canRedo"]:
        return "steps_down"
    if delta > 0 and before["canRedo"]:
        return "steps_up"
    if not delta and after["canUndo"] and not before["canRedo"] and not after["canRedo"]:
        return "content_only"
    return "unknown"


class NativeReceipt(QObject):
    """一次只观察一个外层操作区间。观察器只报告变化，不声称输入归属或文件已经保存。"""

    def __init__(self, root):
        app = QApplication.instance()
        if (not isinstance(app, QApplication) or app.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or app.thread() != QThread.currentThread() or not isinstance(root, QWidget)
                or not isValid(root) or root.thread() != app.thread() or not root.isWindow()):
            raise ValueError("需要专用离屏主线程中的自建根部件")
        super().__init__()
        self._root, self._views = root, _views(root)
        if not self._views or any(type(v) not in (QPlainTextEdit, QTextEdit) for v in self._views):
            raise ValueError("没有明确的原生文本视图")
        self._doc = self._views[0].document()
        self._layout = self._doc.documentLayout()
        self._ticket = self._before = self._candidate = None
        self._invalid = False
        self._events = []
        self._links = {}
        if not self._bound():
            raise ValueError("文档或视图归属不明")
        doc = self._doc
        self._revision = doc.revision()
        self._observed = False
        sources = dict(added=doc.undoCommandAdded, range=doc.contentsChange, changed=doc.contentsChanged,
                       canUndo=doc.undoAvailable, canRedo=doc.redoAvailable,
                       modified=doc.modificationChanged, blocks=doc.blockCountChanged)
        sources.update({f"view{i}": view.textChanged for i, view in enumerate(self._views)})
        for name, signal in sources.items():
            self._links[name] = signal.connect(lambda *args, key=name: self._record(key, *args))

    def _record(self, name, *args):
        """限制单次证据容量。高频通知溢出后失去确认资格，不允许截断后冒充完整。"""
        if name == "changed" and isValid(self._doc):
            self._revision = self._doc.revision()
            self._observed = True
        if self._ticket is not None:
            if len(self._events) >= 48:
                self._invalid = True
            else:
                self._events.append((name, *args))
        else:
            # 观察区间之外出现变化，即使稍后原文又相同，也不跨越这段间隙归因。
            self._candidate = None

    def _bound(self):
        """核实控件、布局、文档及本观察器自身的每个连接，不通过监听者总数推断身份。"""
        return (not self._invalid and all(self._links.values())
                and all(isValid(o) and o.thread() == self.thread() and not o.signalsBlocked()
                        for o in (self._root, self._doc, self._layout, *self._views))
                and self._root.isWindow() and _views(self._root) == self._views
                and self._doc.documentLayout() is self._layout and self._doc.isUndoRedoEnabled()
                and all(v.window() is self._root and v.document() is self._doc
                        and v.textCursor().document() is self._doc for v in self._views))

    def capture(self):
        """开始一次观察。接入时的初始快照标作冷启动，不能代替此前的连续通知。"""
        if not isValid(self) or self.thread() != QThread.currentThread() or self._ticket is not None:
            return None
        if not self._bound() or self._doc.revision() != self._revision:
            self._invalid = True
            return None
        self._before = (*_state(self._doc), self._observed)
        self._ticket = object()
        return self._ticket

    def _compare(self, evidence, before, after):
        """只比较连续观察到的实际回放终点。内部留副本，外部报告不能充当下一次核验的真值。"""
        prior, self._candidate = self._candidate, None
        if evidence in ("notice", "content_only"):
            self._candidate = "steps_down", before.copy(), after.copy(), after.copy()
            return None
        if not prior or prior[0] != evidence or prior[3] != before:
            return None
        _, start, end, _ = prior
        backward = evidence == "steps_down"
        target = start if backward else end
        if backward:
            self._candidate = "steps_up", start, end, after.copy()
        # 已有重做分支和修订号不要求回到原值。这里只比较正文及撤销位置，不能证实命令身份。
        return dict(target="before" if backward else "after",
                    raw=target["digest"] == after["digest"], undo=target["undo"] == after["undo"])

    def finish(self, ticket):
        """在宿主外层调用返回后消费一次凭据。未知结果终止本次绑定，旧票不影响新观察。"""
        if (not isValid(self) or self.thread() != QThread.currentThread()
                or ticket is None or ticket is not self._ticket):
            return None
        before, old, observed = self._before
        events, self._events = self._events, []
        self._ticket = self._before = None
        after, evidence = None, "unknown"
        if self._bound() and self._revision == self._doc.revision():
            after, new = _state(self._doc)
            evidence = _evidence(before, after, old, new, events, len(self._views))
        if evidence == "unknown":
            self._invalid = True
        return dict(evidence=evidence, observedBaseline=observed, before=before, after=after,
                    events=events, compared=self._compare(evidence, before, after))

    def close(self):
        """只断开私有观察连接，不改变文档、光标、工具状态或实际撤销历史。"""
        if self.thread() != QThread.currentThread():
            raise RuntimeError("需要在所属线程解除观察")
        self._invalid = True
        self._ticket = self._before = self._candidate = None
        self._events.clear()
        for link in self._links.values():
            if link:
                QObject.disconnect(link)
        self._links.clear()
        self._root = self._doc = self._layout = None
        self._views = ()
