"""从离屏窗口手势到真实源单元格。异步结果仅是待验证的候选值。"""

import sqlite3
from weakref import ref

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QStandardItem
from shiboken6 import isValid

from .async_tool import AsyncTool
from .cell_binding import _DATA, _UPDATE, check_target, initial_target
from .cell_store import Refused, require
from .form_context import _GestureGuard, _hit, _input_state, _others, _tool_status
from .row_revision import RowRevision


def _plain_item(index):
    """普通原生单元格只接纳以一个整数为全部角色内容的项目。"""
    model = index.model()
    item = model.item(index.row(), index.column())
    require(type(item) is QStandardItem and not item.hasChildren()
            and model.itemData(index) == {int(Qt.DisplayRole): index.data(Qt.EditRole)}, "compound")
    return item


class CellGesture(_GestureGuard):
    """绑定真实源的一笔手势。调用方分别给出获准的控件和实际存储对象。"""

    def __init__(self, point, *, tool, authorized, process, work=None):
        candidate = _hit(point, _tool_status)
        require(candidate is not None and candidate.tool is tool and type(process) is AsyncTool, "scope")
        relation, index = initial_target(tool, authorized, work)
        self._revision = self._item = None
        if work is not None:
            self._revision = RowRevision(work, index.model(), relation.cell, candidate.initial)
        else:
            self._item = _plain_item(index)
        self.binding = relation
        self._work, self._permit, self._pool = work, authorized, process
        self.preview = self._end = None
        self._monitor = None
        self._watches = []
        self._notices = 0
        super().__init__(candidate, lambda ticket: isValid(process) and process.cancel(ticket))
        source = relation.source()
        self._monitor = source.dataChanged.connect(self._notice)
        self._watches.append(self._monitor)
        self._update = None
        if self._revision is not None:
            self._update = source.beforeUpdate.connect(self._before_update)
            self._watches.append(self._update)
            self._receivers = source.receivers(_DATA)
        self._watches.extend(signal.connect(self._interrupt) for signal in
                             (source.destroyed, source.modelAboutToBeReset, source.layoutAboutToBeChanged,
                              source.rowsAboutToBeInserted, source.rowsAboutToBeRemoved, source.rowsAboutToBeMoved,
                              source.columnsAboutToBeInserted, source.columnsAboutToBeRemoved,
                              source.columnsAboutToBeMoved, relation.mapper().currentIndexChanged,
                              relation.mapper().destroyed))
        self._watches.extend(node().destroyed.connect(self._interrupt) for node in relation.chain[:-1])

    def _observe(self, method, *args):
        """两次通知之间可能有接管或重入。原端继续，无法解释的状态只让本笔失效。"""
        try:
            source = self.binding.source()
            require(self._monitor and self._update and source.receivers(_UPDATE) == 1
                    and source.receivers(_DATA) == self._receivers, "update_hook")
            method(source, *args)
        except (Refused, RuntimeError, OSError, sqlite3.Error) as exc:
            self._stop(str(exc) if isinstance(exc, Refused) else "unproven_change")

    def _before_update(self, row, record):
        """原端执行写入前再核一遍连接和实际待写字段，不允许额外回调夹入。"""
        if self._expected is not None:
            self._interrupt()
        elif self._revision is not None:
            self._observe(self._revision.about_to_update, row, record)

    def _notice(self, first, last, roles):
        """看到目标改动就停止旧操作。发布期间只能出现已批准的那次更新。"""
        row, col = self.binding.indices[-1]
        if self._expected is None:
            if self._revision is not None:
                self._observe(self._revision.observe, first, last)
            elif first.row() <= row <= last.row() and first.column() <= col <= last.column():
                self._interrupt()
            return
        self._notices += 1
        if (self._notices != 1 or row != first.row() or row != last.row()
                or not first.column() <= col <= last.column()):
            self._interrupt()

    def _stop(self, reason):
        """解除当前绑定及监视。工作进程迟到的回调不再持有写权。"""
        if not self._closed:
            for link in self._watches:
                if link:
                    QObject.disconnect(link)
            self._watches.clear()
            self._item = self._revision = self.preview = None
        super()._stop(reason)

    def _eligibility(self, widget):
        """过程帧不重复枚举所有对象。开始、最终回调及撤回前重新独立追溯。"""
        if self._ticket is not None and self._pool.active(self._ticket):
            return "ready"
        try:
            require(all(self._watches), "detached")
            index = check_target(widget, self.binding, self._permit, self._work, self._links,
                                 self._monitor, self._update)
            if self._work:
                self._revision.check(index.model())
            else:
                require(_plain_item(index) is self._item, "item_replaced")
            return "ready"
        except Refused as exc:
            return str(exc)
        except (RuntimeError, OSError, sqlite3.Error):
            return "detached"

    def begin(self):
        """只发异步请求，没有发布权转交给子进程。"""
        if self._busy or self.status != "ready" or not self._valid():
            return None
        p = self.tool.mapFrom(self.origin.root, self.origin.point)
        weak = ref(self)

        def receive(ticket, event, value):
            """在途任务不能延长控制器寿命。控制器释放后严禁代为提交。"""
            controller = weak()
            if controller is not None and isValid(controller):
                controller._receive(ticket, event, value)

        self._ticket = self._pool.start(self.tool, p, receive)
        self._lease[0] = self._ticket
        if self._ticket is None:
            self._stop("unavailable")
        else:
            self.status = "preview"
        return self._ticket

    def _enqueue(self, ticket, point, final):
        """只接收当前票，未提交的终点不能被另一帧替换。"""
        if (self._busy or ticket is None or ticket is not self._ticket or self.status != "preview"
                or not self._valid(point)):
            return False
        p = self.tool.mapFrom(self.origin.root, point)
        if final:
            self._end = QPoint(point)
            self.status = "pending"
            ok = self._pool.finish(ticket, p)
        else:
            ok = self._pool.move(ticket, p)
        if not ok:
            self._stop("rejected")
        return ok

    def move(self, ticket, point):
        """把原顺序的移动交给本笔私有手势。"""
        return self._enqueue(ticket, point, False)

    def finish(self, ticket, point):
        """仅确认松手已排队。以最终状态和作品内容验收。"""
        return self._enqueue(ticket, point, True)

    def cancel(self, ticket):
        """即使已提交结束帧，结果回调开始写入前仍可取消。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return False
        self._stop("cancelled")
        return True

    def _receive(self, ticket, event, value):
        """只有完成回调可请求写入，且要重新验证被命中的对象与真实存储。"""
        if not isValid(self) or self._closed or ticket is not self._ticket:
            return
        if event in ("down", "move", "sample") and type(value) is int:
            self.preview = value
            return
        self._ticket = self._lease[0] = self.preview = None
        if event != "up" or self.status != "pending" or type(value) is not int:
            self._stop(event)
            return
        if self._valid(self._end) and self._publish(value):
            self._undo = ticket

    def undo(self, ticket):
        """只能用原票撤销本次真实写入，再次检查来源、可见版本和影响范围。"""
        if self._busy or ticket is None or ticket is not self._undo or not self._valid():
            return "blocked"
        self._undo = None
        if self._publish(self.origin.initial):
            self._stop("reversed")
        return self.status

    def _publish(self, value):
        """不写控件。原件更新后必须由原生映射刷新视图，再分别核对可见值和实际工作对象。"""
        # 两个调用点均已执行 _valid。到写入前不经过事件循环或回调，事务锁内还会复查原件。
        w, root = self.tool, self.origin.root
        if not w.minimum() <= value <= w.maximum() or value == self._current:
            self._stop("unchanged" if value == self._current else "range")
            return False
        before = _input_state(), _others(root, w)
        self._busy = True
        self._heard = None
        self._notices = 0
        self._expected = value
        attempted = False
        try:
            source = self.binding.source()
            row, col = self.binding.indices[-1]
            old, self._current = self._current, value
            if self._work:
                revision = self._revision
                stored, _ = self._work.publish(source, self.binding.cell, old, value, revision.version,
                                               revision=revision)
                attempted = True
                require(stored == "stored" and source.selectRow(row), "uncertain")
            else:
                attempted = True
                require(source.setData(source.index(row, col), value, Qt.EditRole), "uncertain")
            require(not self._closed and self._heard == value and self._notices == 1
                    and source.index(row, col).data(Qt.EditRole) == value
                    and w.value() == w.sliderPosition() == value
                    and before == (_input_state(), _others(root, w))
                    and self._eligibility(w) == "ready", "uncertain")
            self.status = "file_verified" if self._work else "cell_verified"
            return True
        except (RuntimeError, OSError, Refused, sqlite3.Error) as exc:
            self._stop("uncertain" if attempted else str(exc) if isinstance(exc, Refused) else "unavailable")
            return False
        finally:
            self._busy = False
            self._expected = None
