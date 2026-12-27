"""专用离屏画布的原生历史桥。每笔仅持有一个已确认的几何差异，不在拖动期间占用全局宏。"""

from contextlib import contextmanager

from PySide6.QtCore import QObject, QPointF, QTimer
from PySide6.QtGui import QUndoCommand
from shiboken6 import isValid


def _ancestry(item):
    """从实际视觉父链核对作品身份。相同位置、名称和尺寸不能代替同一个对象。"""
    result = []
    while item is not None and isValid(item):
        item = item.parentItem()
        if item is not None:
            result.append(item)
    return tuple(result)


class _Move(QUndoCommand):
    """原生处理器已经落下首次位移。以后只回放本项，不恢复整幅画布。"""

    def __init__(self, journal, item, before, after, source):
        super().__init__("移动图形节点")
        self.journal, self.item = journal, item
        self.before, self.after = before, after
        self.parents = _ancestry(item)
        self.scope = journal.stack.parent()
        self.source, self.first = source, True

    def _apply(self, old, new):
        """过期对象或意外改动不能被陈旧历史覆盖。保留异常供上层核实。"""
        journal, item = self.journal, self.item
        # 本端放弃后续写入不能废掉用户仍可使用的其他已确认命令。
        if (not isValid(item) or not isValid(journal.window)
                or not isValid(journal.stack) or journal.stack.parent() is not self.scope
                or item.window() is not journal.window or _ancestry(item) != self.parents
                or item.position().toTuple() != old or journal.playing or item in journal.live):
            journal.damage()
            return
        with journal.play(item, old, new):
            item.setPosition(QPointF(*new))
            if not isValid(item) or item.position().toTuple() != new:
                journal.damage()

    def redo(self):
        """入栈时 Qt 会自动调用一次 redo，避免再次修改已经实时生效的对象。"""
        if self.first:
            self.first = False
        else:
            self._apply(self.before, self.after)

    def undo(self):
        """仅恢复此次手势之前的节点位置。"""
        self._apply(self.after, self.before)


class MotionHistory(QObject):
    """宿主明确提供现有栈并允许登记两路位移。独立观察栈游标、保存点及外部历史变化。"""

    def __init__(self, window, stack):
        super().__init__(window)
        self.window, self.stack = window, stack
        self.live = set()
        self.playing = self.receipt = self.observer = None
        self.uncertain = False
        self.failed = self.publishing = False
        self.serial = self.writes = 0
        stack.indexChanged.connect(self._index_changed)
        stack.cleanChanged.connect(self._clean_changed)

    def damage(self):
        """异常的真实改动可能没有对应的历史，保留现场并撤销本端主动回放资格。"""
        self.receipt = None
        self.failed = True
        if not self.uncertain:
            self.uncertain = True
            # 避开原生 push / undo / redo 正在修改栈和递归通知的时段。
            QTimer.singleShot(0, self, self._mark_dirty)

    def _mark_dirty(self):
        """历史不完整时不能让宿主把未登记的位移当作已保存。"""
        if (self.uncertain and not self.publishing and self.playing is None and isValid(self.stack)
                and not self.stack.signalsBlocked() and (self.stack.index() == self.stack.count()
                                                       or self.stack.canRedo())):
            self.stack.resetClean()

    def _index_changed(self, *_):
        """不在自有发布期间发生的历史动作，不能被归入正在进行的手势。"""
        self.serial += 1
        if not self.publishing:
            self.receipt = None
            if self.live:
                self.damage()

    def _clean_changed(self, *_):
        """提交边界外改变保存点会让半笔手势的历史语义不明。"""
        if self.live and not self.publishing:
            self.damage()

    @contextmanager
    def play(self, item, old, new):
        """回放中同一轴也只能向预期位置移动一次，短暂离开又还原不能通过。"""
        expected = {axis for axis in range(2) if old[axis] != new[axis]}
        seen = set()
        self.playing = item, new, seen
        try:
            yield
        finally:
            self.playing = None
            if self.observer and self.observer() and isValid(self.observer()) and seen != expected:
                self.damage()

    def shape(self):
        """空宏、未完成宏和已有重做分支都不能直接接入。"""
        s = self.stack
        if not isValid(s):
            return None
        return (s.index(), s.count(), s.cleanIndex(), s.canUndo(), s.canRedo(), self.serial)

    def writable(self, *, user=False):
        """只有用户当前生成的新动作可以主动分叉原先的重做历史。"""
        state = self.shape()
        return (state is not None and not self.failed and not self.publishing and self.playing is None
                and self.stack.isActive() and not self.stack.signalsBlocked() and not self.stack.undoLimit()
                and bool(state[0]) == state[3] and (state[0] < state[1]) == state[4]
                and (user or not state[4]))

    def commit(self, item, before, source):
        """在原生交还捕获后登记本路变化。同一时刻另一工具仍可能保持按住。"""
        self.live.discard(item)
        if not isValid(item) or not self.writable(user=source == "user"):
            self.damage()
            return
        after = item.position().toTuple()
        if before == after:
            return
        stack = self.stack
        index, _, clean, _, _, serial = self.shape()
        if clean > index:
            clean = -1
        cmd = _Move(self, item, before, after, source)
        self.publishing = True
        try:
            stack.push(cmd)
        finally:
            self.publishing = False
        if (self.shape() != (index+1, index+1, clean, True, False, serial+1)
                or not isValid(cmd) or stack.command(index) is not cmd
                or not isValid(item) or item.position().toTuple() != after or self.failed):
            self.damage()
            return
        self.writes += 1
        self.receipt = (cmd, False) if source == "peer" else None

    def replay(self, receipt, *, redo=False):
        """只有本路仍处在相应栈顶的命令可以主动回退或恢复。主端继续直接使用原生栈。"""
        if (not self.receipt or self.receipt[0] is not receipt or self.receipt[1] != redo
                or not isValid(receipt) or self.live or self.publishing or self.failed
                or not isValid(self.stack) or self.stack.signalsBlocked() or not isValid(receipt.item)):
            return "blocked"
        observer = self.observer() if self.observer else None
        if not observer or not isValid(observer) or not observer.settled():
            return "blocked"
        positions = {item: item.position().toTuple() for item in observer.items}
        stack, old = self.stack, self.shape()
        pos = old[0] - int(not redo)
        start, end = (receipt.before, receipt.after) if redo else (receipt.after, receipt.before)
        if (pos < 0 or pos != old[1]-1 or stack.command(pos) is not receipt
                or receipt.item.position().toTuple() != start or (not old[4] if redo else not old[3])):
            return "blocked"
        self.publishing = True
        try:
            stack.redo() if redo else stack.undo()
        finally:
            self.publishing = False
        new = self.shape()
        positions[receipt.item] = end
        if (self.failed or not new or not observer.settled()
                or any(not isValid(item) or item.position().toTuple() != pos for item, pos in positions.items())
                or new[0] != old[0]+(1 if redo else -1)
                or new[1:3] != old[1:3] or new[5] != old[5]+1 or not isValid(receipt.item)
                or receipt.item.position().toTuple() != end):
            self.damage()
            self._mark_dirty()
            return "unknown"
        self.receipt = receipt, not redo
        return "verified"
