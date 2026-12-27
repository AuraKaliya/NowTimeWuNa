"""受控既有整数模型。保留原生行、对象和通知，只给第二路增加独立版本见证。"""

import os

from PySide6.QtCore import QObject, QThread, Qt
from PySide6.QtGui import QGuiApplication, QStandardItem, QStandardItemModel
from shiboken6 import isValid

from .value_publication import ValuePort


class _ObservedRows:
    """沿用端口的票据协议。每个对象是原有行中的一格，版本只在本次观察中有效。"""

    def __init__(self, model, controlled):
        app = QGuiApplication.instance()
        self.thread = QThread.currentThread()
        if (not isinstance(app, QGuiApplication) or app.thread() != self.thread
                or app.platformName() != "offscreen" or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or type(model) is not QStandardItemModel or not isValid(model) or model.thread() != self.thread
                or model.signalsBlocked() or model.columnCount() != 1 or model.rowCount() < 2):
            raise ValueError("只支持本线程的专用离屏标准单列模型")
        self.model = model
        self.items = tuple(model.item(i, 0) for i in range(model.rowCount()))
        self.allowed = controlled is True
        self.stopped = False
        self.waiting = self.publishing = None
        self.links = []
        values = self._read()
        if values is None:
            raise ValueError("需要已有的可编辑整型单元格")
        self.rows = tuple((v, 0) for v in values)
        self.links = [model.itemChanged.connect(self._item), model.dataChanged.connect(self._data)]
        for signal in (model.modelAboutToBeReset, model.layoutAboutToBeChanged, model.destroyed,
                       model.rowsAboutToBeInserted, model.rowsAboutToBeRemoved, model.rowsAboutToBeMoved,
                       model.columnsAboutToBeInserted, model.columnsAboutToBeRemoved, model.columnsAboutToBeMoved):
            self.links.append(signal.connect(self._stop))

    def _stop(self, *_):
        """身份、版本或收件时序无法确认时不再发起新操作。"""
        self.stopped = True
        # 原模型可能已经销毁了被替换项。不要让绑定层继续缓存失效的非 QObject 包装。
        self.items = ()

    def _read(self):
        """逐项核对原生对象身份。相同值的新单元格不能承接旧操作。"""
        m = self.model
        if (self.stopped or not isValid(m) or m.thread() != self.thread or m.signalsBlocked()
                or not all(self.links) or m.columnCount() != 1 or m.rowCount() != len(self.items)):
            return None
        values = []
        for i, item in enumerate(self.items):
            if (type(item) is not QStandardItem or not isValid(item) or m.item(i, 0) is not item
                    or item.hasChildren() or not item.isEditable() or not item.isEnabled()):
                return None
            roles = m.itemData(m.index(i, 0))
            v = roles.get(int(Qt.DisplayRole))
            if len(roles) != 1 or type(v) is not int or not -(2**31) <= v < 2**31:
                return None
            values.append(v)
        return tuple(values)

    def _item(self, item):
        """原端也走标准 setData。见到单元格改变时提前记录版本，等待对应范围通知闭合。"""
        values = self._read()
        if values is None or self.waiting is not None:
            self._stop()
            return
        i = item.row()
        changed = [k for k, v in enumerate(values) if v != self.rows[k][0]]
        if changed != [i] or self.items[i] is not item:
            self._stop()
            return
        self.rows = self.rows[:i] + ((values[i], self.rows[i][1]+1),) + self.rows[i+1:]
        self.waiting = i
        if self.publishing is not None and self.rows != self.publishing:
            self._stop()

    def _data(self, start, end, roles):
        """只接受刚才一格的原生 DisplayRole、EditRole 同步通知。"""
        if (self.waiting is None or start != end or start != self.model.index(self.waiting, 0)
                or sorted(roles) != [int(Qt.DisplayRole), int(Qt.EditRole)] or not self.live()):
            self._stop()
        self.waiting = None

    def live(self):
        """重新读全表，避免把失联或未见证的变化解释成仍然原样。"""
        if QThread.currentThread() != self.thread:
            return False
        if self._read() != tuple(v for v, _ in self.rows):
            self._stop()
        return not self.stopped

    def ready(self):
        """不在未完成的原生通知中再申请草稿。"""
        return self.allowed and self.publishing is None and self.waiting is None and self.live()

    def publish(self, edit):
        """不调用补偿写入。写入后的任何越界影响都可能已对观察者可见。"""
        if self.publishing is not None or self.waiting is not None:
            return "busy" if not self.stopped else "blocked"
        if not self.ready():
            return "blocked"
        i = edit.index
        if self.rows[i] != (edit.original, edit.version):
            return "conflict"
        if edit.original == edit.target:
            return "unchanged"
        self.publishing = self.rows[:i] + ((edit.target, edit.version+1),) + self.rows[i+1:]
        try:
            ok = self.model.setData(self.model.index(i, 0), edit.target, Qt.EditRole)
            if ok and self.waiting is None and self.rows == self.publishing and self.live():
                return "committed"
        except Exception:
            self._stop()
        finally:
            self.publishing = None
        self._stop()
        return "unknown"

    def close(self):
        """只撤下本端安装的观察连接，不动任何既有模型或其它观察者。"""
        self._stop()
        for link in self.links:
            if link:
                QObject.disconnect(link)
        self.links.clear()


class ExistingRows(ValuePort):
    """默认只读。宿主明确保证从绑定起的受控通知范围后，才允许修改已有一格。"""

    def __init__(self, model, *, controlled=False):
        super().__init__(_ObservedRows(model, controlled))

    def state(self):
        """值从已复核的原模型读取，版本从本次接入期间的可见通知累计。"""
        if not self._doc.live():
            raise RuntimeError("原生单元格版本已经无法确认")
        return tuple(zip(*self._doc.rows))

    def close(self):
        """失效本端票据，原生模型仍归宿主持有。"""
        if QThread.currentThread() != self._doc.thread:
            raise RuntimeError("必须在登记线程解除观察")
        self._doc.close()
        self._last = self._draft = None
