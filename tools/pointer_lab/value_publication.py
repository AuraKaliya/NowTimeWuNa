"""把受控作品的全部标量放在一个原生 Qt 角色内。只在最终发布时替换一次不可变值。"""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os

from PySide6.QtCore import QEvent, QThread, Qt
from PySide6.QtGui import QGuiApplication, QStandardItem, QStandardItemModel
from shiboken6 import isValid


ROLE = int(Qt.UserRole) + 1
_LATEST = object()


def _scalar(value):
    """仅接收原生有符号 32 位整数。各控件自己的取值范围由其宿主复核。"""
    return type(value) is int and -(2**31) <= value < 2**31


def _encode(rows):
    """值和对应版本共同构成一个独立的 Qt 字符串。"""
    return json.dumps(rows, separators=(",", ":"))


def _decode(text):
    """拒绝非规范的记录，保证写入前和读回后的解析契约相同。"""
    rows = json.loads(text)
    if (type(rows) is not list or not rows or _encode(rows) != text
            or any(type(row) is not list or len(row) != 2 or not _scalar(row[0])
                   or type(row[1]) is not int or row[1] < 0 for row in rows)):
        raise ValueError("作品位置或版本异常")
    return tuple(map(tuple, rows))


def _read(model):
    """只支持自建的单记录模型。不把第三方多行模型私自改造成这种结构。"""
    if (type(model) is not QStandardItemModel or not isValid(model)
            or model.thread() != QThread.currentThread() or model.rowCount() != 1 or model.columnCount() != 1
            or model.item(0, 0) is None or model.item(0, 0).hasChildren()):
        raise ValueError("需要同线程单记录模型")
    roles = model.itemData(model.index(0, 0))
    if len(roles) != 1 or type(roles.get(ROLE)) is not str:
        raise ValueError("作品记录的角色异常")
    return _decode(roles[ROLE])


def read_model(model):
    """从公开模型一次性读出全部值和版本，不使用端口缓存。"""
    return tuple(zip(*_read(model)))


@dataclass(frozen=True)
class _Edit:
    """一次操作只取得单个对象的版本资格。"""

    index: int
    original: int
    version: int
    target: int


class _Document:
    """两个端口共享一个同步发布点。原生通知全部照常送达，通知回调不能嵌套发布。"""

    def __init__(self, values, authority):
        self.thread = QThread.currentThread()
        self.model = QStandardItemModel(1, 1)
        self.cell = QStandardItem()
        self.rows = tuple((v, 0) for v in values)
        self.cell.setData(_encode(self.rows), ROLE)
        self.model.setItem(0, 0, self.cell)
        self.allowed = authority is True
        self.stopped = False
        self.pending = None
        self.notices = set()
        self.model.dataChanged.connect(self._data)
        self.model.itemChanged.connect(self._item)
        for signal in (self.model.rowsAboutToBeInserted, self.model.rowsAboutToBeRemoved,
                       self.model.columnsAboutToBeInserted, self.model.columnsAboutToBeRemoved,
                       self.model.layoutAboutToBeChanged, self.model.modelAboutToBeReset, self.model.destroyed):
            signal.connect(self._stop)

    def _stop(self, *_):
        """一旦授权范围或发布证据不完整，拒绝两路后续写入。"""
        self.stopped = True

    def _matches(self, expected):
        """同一个真实单元格，恰好一份完整版本，且未屏蔽通知。"""
        try:
            return (not self.stopped and isValid(self.model) and isValid(self.cell)
                    and not self.model.signalsBlocked() and self.model.item(0, 0) is self.cell
                    and _read(self.model) == expected)
        except (ValueError, RuntimeError, RecursionError):
            return False

    def _notice(self, kind, valid):
        """通知过程中核对实际已公开内容。既不能隐去额外写入，也不尝试倒写。"""
        if not valid or kind in self.notices or self.pending is None or not self._matches(self.pending):
            self._stop()
        self.notices.add(kind)

    def _data(self, start, end, roles):
        """按原生角色和实际行列检查变更范围。"""
        self._notice("data", start == end == self.model.index(0, 0) and roles == [ROLE])

    def _item(self, item):
        """保留单元格自身的原生通知作为另一项交付证据。"""
        self._notice("item", item is self.cell)

    def ready(self):
        """不在 GUI 线程、未被授权、已失联或同步发布中均拒绝新草稿。"""
        if self.thread != QThread.currentThread() or not self.allowed or self.pending is not None:
            return False
        if not self._matches(self.rows):
            self._stop()
        return not self.stopped

    def publish(self, edit):
        """从最新一版拷贝未改对象，在普通内存中验证候选，然后调用一次原生 setData。"""
        if self.pending is not None:
            return "busy"
        if not self.ready():
            return "blocked"
        i = edit.index
        if self.rows[i] != (edit.original, edit.version):
            return "conflict"
        if edit.original == edit.target:
            return "unchanged"
        candidate = self.rows[:i] + ((edit.target, edit.version+1),) + self.rows[i+1:]
        encoded = _encode(candidate)
        verified = _decode(encoded)
        if (len(verified) != len(self.rows) or verified[i] != (edit.target, edit.version+1)
                or any(row != self.rows[n] for n, row in enumerate(verified) if n != i)):
            return "blocked"
        self.notices.clear()
        self.pending = candidate
        try:
            done = self.model.setData(self.model.index(0, 0), encoded, ROLE)
            if done and self.notices == {"item", "data"} and self._matches(candidate):
                self.rows = candidate
                return "committed"
            self._stop()
            return "unknown"
        except Exception:
            self._stop()
            return "unknown"
        finally:
            self.pending = None


class ValuePort:
    """本端暂存一个值，只能独立撤回最近成功的那一笔。"""

    def __init__(self, doc):
        self._doc = doc
        self._draft = self._last = None

    @property
    def model(self):
        """供受信观察者只读。直接调用模型写接口越过本实验的授权。"""
        return self._doc.model

    def state(self):
        """回调内也从实际模型读取公开值，不读发布前缓存。"""
        return read_model(self.model)

    def snapshot(self):
        """返回当前公开的所有值。"""
        return self.state()[0]

    def versions(self):
        """返回各对象修订号。"""
        return self.state()[1]

    def prepare(self, index):
        """按本端实际登记顺序申请一次性票，不与另一端共享草稿。"""
        if (not self._doc.ready() or self._draft is not None or type(index) is not int
                or not 0 <= index < len(self._doc.rows)):
            return None
        v, revision = self._doc.rows[index]
        ticket = object()
        self._draft = ticket, _Edit(index, v, revision, v)
        return ticket

    def _owns(self, ticket):
        """严格按对象身份核对票据与所属线程。"""
        return (self._doc.thread == QThread.currentThread() and self._draft is not None
                and self._draft[0] is ticket)

    def eligibility(self, ticket):
        """在工具实际接收下一帧之前核对端口、草稿和目标版本。"""
        if not self._owns(ticket) or not self._doc.ready():
            return "blocked"
        edit = self._draft[1]
        return "active" if self._doc.rows[edit.index] == (edit.original, edit.version) else "conflict"

    def preview(self, ticket, value):
        """私有内存更新，不修改 Qt 模型。"""
        if not self._owns(ticket) or not _scalar(value) or not self._doc.ready():
            return False
        edit = self._draft[1]
        self._draft = ticket, _Edit(edit.index, edit.original, edit.version, value)
        return True

    def cancel(self, ticket):
        """丢弃当前未发布的草稿。"""
        if not self._owns(ticket):
            return False
        self._draft = None
        return True

    def commit(self, ticket):
        """一次提交尝试消耗有效票。结果未知时由文档同时停用两个端口。"""
        if not self._owns(ticket):
            return "blocked"
        (_, edit), self._draft = self._draft, None
        status = self._doc.publish(edit)
        if status == "committed":
            self._last = ticket, _Edit(edit.index, edit.target, edit.version+1, edit.original)
        return status

    def undo_last(self, *, expected=_LATEST):
        """核对所指的原操作，再按相同协议发布一笔逆修改，保留其它图元新版本。"""
        if (self._doc.thread != QThread.currentThread() or self._draft is not None or self._last is None
                or expected is not _LATEST and expected is not self._last[0]):
            return "blocked"
        (_, edit), self._last = self._last, None
        return self._doc.publish(edit)


@contextmanager
def workspace(initial_values, *, single_record=False):
    """只在专用 Qt 离屏线程建模。默认仅观察，宿主显式承诺单记录语义才能发布。"""
    app = QGuiApplication.instance()
    if (not isinstance(app, QGuiApplication) or app.thread() != QThread.currentThread()
            or app.platformName() != "offscreen" or os.environ.get("QT_QPA_PLATFORM") != "offscreen"):
        raise RuntimeError("仅支持专用离屏 Qt 主线程")
    values = tuple(initial_values)
    if not values or not all(map(_scalar, values)):
        raise ValueError("需要非空的整型作品")
    doc = _Document(values, single_record)
    try:
        yield ValuePort(doc), ValuePort(doc)
    finally:
        doc._stop()
        if isValid(doc.model):
            doc.model.deleteLater()
            app.sendPostedEvents(doc.model, QEvent.DeferredDelete)
