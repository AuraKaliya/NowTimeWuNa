"""从标准 Qt 表单追溯到源单元格。按声明的写入范围检查映射、代理、视图与存储别名。"""

from dataclasses import dataclass
from weakref import ref

from PySide6.QtCore import (QIdentityProxyModel, QModelIndex, QSortFilterProxyModel, QTransposeProxyModel,
                            Qt, SIGNAL)
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtSql import QSqlQueryModel, QSqlTableModel
from PySide6.QtWidgets import QApplication, QDataWidgetMapper, QStyledItemDelegate
from shiboken6 import isValid

from .binding_inventory import inventory, native_users
from .cell_store import Cell, Refused, WorkFile, require
from .form_context import _root, _tool_status, _TOOLS


_PROXIES = (QIdentityProxyModel, QSortFilterProxyModel, QTransposeProxyModel)
_DATA = SIGNAL("dataChanged(QModelIndex,QModelIndex,QList<int>)")
_UPDATE = SIGNAL("beforeUpdate(int,QSqlRecord&)")


@dataclass(frozen=True, eq=False)
class Binding:
    """只保存当前关系的弱引用。发现结果不延长无父级宿主的寿命。"""

    mapper: ref
    chain: tuple
    indices: tuple
    vertical: bool
    cell: Cell | None

    def same(self, later):
        """同值、同名或相同行号均不足以接续一笔操作。"""
        return (len(self.chain) == len(later.chain) and self.cell == later.cell
                and self.mapper() is not None and self.mapper() is later.mapper()
                and self.indices == later.indices and self.vertical == later.vertical
                and all(a() is not None and a() is b() for a, b in zip(self.chain, later.chain, strict=True)))

    def source(self):
        """仅在仍可观察相同原生实例时取得源对象。"""
        src = self.chain[-1]()
        require(src is not None and isValid(src), "detached")
        return src


def _walk(model, index=None):
    """最多八层单源原生代理。每层做往返定位，禁止按内容和值猜测源行。"""
    chain, indices = [], []
    while True:
        require(type(model) in (*_PROXIES, QStandardItemModel, QSqlTableModel), "unsupported")
        require(len(chain) < 9 and model is not None and isValid(model)
                and not model.signalsBlocked() and all(model is not other for other in chain), "chain")
        chain.append(model)
        if index is not None:
            require(index.isValid() and index.model() is model and not index.parent().isValid(), "index")
            indices.append((index.row(), index.column()))
        if type(model) not in _PROXIES:
            return tuple(chain), tuple(indices)
        if index is not None:
            previous = model.mapToSource(index)
            require(previous.isValid() and model.mapFromSource(previous) == index, "roundtrip")
            index = previous
        model = model.sourceModel()


def _index(mapper, section):
    """按 Qt 水平或垂直映射分别解释当前行与属性列。"""
    current = mapper.currentIndex()
    require(current >= 0 and section >= 0 and not mapper.rootIndex().isValid(), "selection")
    row, column = (current, section) if mapper.orientation() == Qt.Horizontal else (section, current)
    return mapper.model().index(row, column, QModelIndex())


def resolve(widget, work=None):
    """解析当前选中的单元。只返回模型引用、坐标和已核准文件的键，不读取其它业务文本。"""
    return _resolve(widget, work, inventory())


def _resolve(widget, work, scan):
    """一次性视图只在本轮同步核对期间复用，事件返回后必须重新发现。"""
    root = _root()
    require(root is not None and type(widget) in _TOOLS and isValid(widget) and widget.window() is root, "scope")
    require(not scan.incomplete, "unknown")
    mapped = [m for m in scan.mappers if m.mappedSection(widget) >= 0]
    require(len(mapped) == 1, "ambiguous" if mapped else "unmapped")
    m = mapped[0]
    section = m.mappedSection(widget)
    require(m.mappedWidgetAt(section) is widget and bytes(m.mappedPropertyName(widget)) == b"value"
            and type(m.itemDelegate()) is QStyledItemDelegate and not m.signalsBlocked(), "binding")
    ancestry, _ = _walk(m.model())
    require(type(ancestry[-1]) in (QStandardItemModel, QSqlTableModel), "unsupported")
    chain, indices = _walk(m.model(), _index(m, section))
    source = chain[-1]
    row, column = indices[-1]
    cell = None
    if type(source) is QSqlTableModel:
        require(type(work) is WorkFile and work.matches(source), "file_scope")
        key = source.primaryKey()
        fields = source.record()
        require(key.count() == 1 and fields.indexOf(key.fieldName(0)) >= 0, "primary_key")
        value = source.index(row, fields.indexOf(key.fieldName(0))).data(Qt.EditRole)
        require(type(value) is int, "primary_key")
        cell = Cell(source.tableName(), value, fields.fieldName(column))
    else:
        require(type(source) is QStandardItemModel and work is None, "unsupported")
    return Binding(ref(m), tuple(map(ref, chain)), indices, m.orientation() == Qt.Vertical, cell)


def _dependencies(scan, users, chain, indices, work):
    """不能以观察到的通知数量白名单化新路径。只核对通往同一源的那条链。"""
    src = chain[-1]
    for p in scan.proxies:
        if p not in chain and p.sourceModel() in chain:
            raise Refused("other_proxy")
    if work:
        # 同一文件上多个独立缓存，即使表面不同，也可能共享键或留有过期读数。
        for obj in scan.models:
            if obj is src or not isinstance(obj, QSqlQueryModel):
                continue
            require(type(obj) is QSqlTableModel, "unknown_query")
            if work.matches(obj):
                require(obj.tableName().casefold() != src.tableName().casefold(), "shared_table")
    require(all(model not in chain for _, model in users.links), "view")
    require(not users.incomplete, "unknown_view")
    for model, (_, field) in zip(chain, indices, strict=True):
        if type(model) is QSortFilterProxyModel:
            require(not model.filterRegularExpression().pattern() and model.sortColumn() != field,
                    "dynamic_mapping")


def _editors(scan, chain, indices, wide, monitor):
    """逐个核对同源编辑器。SQL selectRow 会刷新整行，普通标准模型只通知目标格。"""
    occupied = 0
    widgets = QApplication.allWidgets()
    for m in scan.mappers:
        if m.model() not in chain:
            continue
        require(not m.signalsBlocked() and m.submitPolicy() == QDataWidgetMapper.SubmitPolicy.ManualSubmit
                and type(m.itemDelegate()) is QStyledItemDelegate, "delegate")
        for other in widgets:
            field = m.mappedSection(other)
            if field < 0:
                continue
            _, location = _walk(m.model(), _index(m, field))
            if location[-1] == indices[-1] or wide and location[-1][0] == indices[-1][0]:
                occupied += 1
    require(occupied == 1, "coupled")
    for model in chain:
        # 已知每个直接映射器、链内子代理各订阅一次。多出的连接只能否决，不能授权。
        expected = sum(m.model() is model for m in scan.mappers)
        expected += sum(p.sourceModel() is model for p in scan.proxies)
        if model is chain[-1] and monitor is not None:
            require(bool(monitor), "detached")
            expected += 1
        if type(model) is QStandardItemModel:
            expected += 1
            require(not model.receivers(SIGNAL("itemChanged(QStandardItem*)")), "listener")
        require(model.receivers(_DATA) == expected, "listener")


def check_target(widget, expected, authorized, work=None, links=None, monitor=None, update=None):
    """预演与提交各核一次。真实源须与调用方原有授权准确相同。"""
    return _checked(widget, expected, authorized, work, links, monitor, update)[1]


def initial_target(widget, authorized, work):
    """初始化时一次核实定位和授权，返回同一次发现的绑定与原始索引。"""
    return _checked(widget, None, authorized, work, None, None, None)


def _checked(widget, expected, authorized, work, links, monitor, update):
    """仅在当前同步检查内共享对象清单，下一次入口重新枚举。"""
    status = _tool_status(widget, links)
    require(status == "ready", status)
    # 先读标准部件的已有模型，首次拿到的原生包装也必须进入这次清单。
    users = native_users()
    scan = inventory()
    current = _resolve(widget, work, scan)
    require(expected is None or current.same(expected), "rebound")
    source = current.source()
    row, column = current.indices[-1]
    index = source.index(row, column)
    if work is None:
        require(type(authorized) is QModelIndex and authorized == index and authorized.model() is source, "scope")
        require(type(source.item(row, column)) is QStandardItem, "compound")
    else:
        require(type(authorized) is Cell and type(authorized.key) is int and type(authorized.table) is str
                and type(authorized.field) is str and current.cell == authorized, "scope")
        # 若宿主借 beforeUpdate 校验或改变值，不能用数据库直写绕开该处理。
        require((update is None or bool(update)) and source.receivers(_UPDATE) == int(update is not None),
                "update_hook")
        require(not source.isDirty() and not source.filter() and not source.canFetchMore(QModelIndex())
                and source.editStrategy() == source.EditStrategy.OnFieldChange, "model_pending")
    require(index.flags() & Qt.ItemIsEditable and index.flags() & Qt.ItemIsEnabled, "readonly")
    chain = tuple(item() for item in current.chain)
    require(all(m is not None and isValid(m) for m in chain), "detached")
    _dependencies(scan, users, chain, current.indices, work)
    _editors(scan, chain, current.indices, work is not None, monitor)
    for model, (r, c) in zip(chain, current.indices, strict=True):
        value = model.index(r, c).data(Qt.EditRole)
        require(type(value) is int and value == widget.value(), "draft")
    return current, index
