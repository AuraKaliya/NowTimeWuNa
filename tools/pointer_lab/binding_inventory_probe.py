"""验证仅凭已有绑定的发现范围。只在独立离屏进程创建内存对象，不打开窗口或数据库。"""

from concurrent.futures import ThreadPoolExecutor
from gc import collect
from math import ceil
from statistics import median
from time import perf_counter_ns
import json
import os
import weakref

from PySide6.QtCore import (QAbstractItemModel, QConcatenateTablesProxyModel, QEvent, QIdentityProxyModel,
                            QObject, QSortFilterProxyModel, QStringListModel, QThread, QTimer,
                            QTransposeProxyModel, Qt, qVersion)
from PySide6.QtGui import QStandardItemModel
from PySide6.QtSql import QSqlDatabase, QSqlQueryModel, QSqlRelationalTableModel, QSqlTableModel
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QComboBox, QDataWidgetMapper, QSlider, QTableView, QTreeView
from shiboken6 import Shiboken

from .binding_inventory import inventory, native_users


def _check(ok, reason):
    """不能把空清单或槽内异常当作通过。"""
    if not ok:
        raise RuntimeError(reason)


def _dispose(*objects):
    """只回收本进程自建的合成对象。"""
    for obj in objects:
        if Shiboken.isValid(obj):
            obj.deleteLater()
            QApplication.sendPostedEvents(obj, QEvent.DeferredDelete)


def _same(observed, originals):
    """只比较身份，不假设枚举顺序稳定。"""
    return len(observed) == len(originals) and all(any(entry is item for entry in observed) for item in originals)


def _mapping(widget, proxy, row, section, vertical):
    """创建没有父级、实际持有原生映射的对象。"""
    mapper = QDataWidgetMapper()
    mapper.setModel(proxy)
    mapper.setSubmitPolicy(QDataWidgetMapper.ManualSubmit)
    if vertical:
        mapper.setOrientation(Qt.Vertical)
        mapper.addMapping(widget, section, b"maximum")
    else:
        mapper.addMapping(widget, section)
    mapper.setCurrentIndex(row)
    return mapper


def _locate(widget, pool):
    """验收侧仅凭即时清单和目标控件，追溯此合成夹具的标准映射。"""
    mapper, = [m for m in pool.mappers if m.mappedSection(widget) >= 0]
    section, current = mapper.mappedSection(widget), mapper.currentIndex()
    horizontal = mapper.orientation() == Qt.Horizontal
    row, column = (current, section) if horizontal else (section, current)
    model = mapper.model()
    index = model.index(row, column, mapper.rootIndex())
    steps = []
    while any(model is p for p in pool.proxies):
        _check(len(steps) < len(pool.proxies), "代理链未闭合")
        steps.append(type(model).__name__)
        index = model.mapToSource(index)
        model = model.sourceModel()
    _check(index.isValid() and index.model() is model and any(model is m for m in pool.models),
           "未能追溯终端模型")
    return dict(horizontal=horizontal, mapped=(row, column), source=(index.row(), index.column()),
                property=bytes(mapper.mappedPropertyName(widget)).decode(), proxies=steps)


def _relations():
    """两个无父级映射器、相反方向和非默认属性，核对更新、重绑与原始观察的副作用。"""
    m = QStandardItemModel(3, 2)
    for i, row in enumerate(((41, 70), (19, 90), (62, 40))):
        for j, value in enumerate(row):
            m.setData(m.index(i, j), value)
    ordered = QSortFilterProxyModel()
    ordered.setSourceModel(m)
    ordered.sort(0, Qt.DescendingOrder)
    identity, transpose = QIdentityProxyModel(), QTransposeProxyModel()
    identity.setSourceModel(ordered)
    transpose.setSourceModel(ordered)
    a, b = QSlider(), QSlider()
    first = _mapping(a, identity, 1, 0, False)
    second = _mapping(b, transpose, 0, 1, True)
    _check(first.parent() is None and second.parent() is None and not QApplication.instance().findChildren(
        QDataWidgetMapper), "无父级反例不存在")
    spies = [QSignalSpy(s) for s in (m.dataChanged, m.modelReset, first.currentIndexChanged,
                                    second.currentIndexChanged, a.valueChanged, b.rangeChanged)]
    timer = QTimer()
    timer.setSingleShot(True)
    timer.start(0)
    start = a.value(), b.maximum()
    for _ in range(12):
        pool = inventory()
        _check(not pool.incomplete and _same(pool.mappers, (first, second)) and _same(pool.models, (m,))
               and _same(pool.proxies, (ordered, identity, transpose)), "未发现全部标准对象")
    notices = [s.count() for s in spies]
    _check(all(s.isValid() for s in spies) and not any(notices) and timer.isActive() and
           start == (a.value(), b.maximum()) == (41, 40), "扫描改变了宿主或推进了事件队列")
    timer.stop()
    direct, flipped = _locate(a, pool), _locate(b, pool)
    _check(direct["source"] == (0, 0) and direct["property"] == "value"
           and flipped["source"] == (2, 1) and flipped["property"] == "maximum", "行列或目标属性错误")
    m.setData(m.index(2, 1), 63)
    actual = a.value(), b.maximum()
    _check(actual == (41, 63) and spies[0].count() == 1 and spies[-1].count() == 1, "真实映射未生效")
    second.clearMapping()
    second.addMapping(b, 0, b"value")
    second.toFirst()
    updated = _locate(b, inventory())
    _check(updated["source"] == (2, 0) and updated["property"] == "value" and b.value() == 62,
           "同一个映射器上的重绑未生效")
    _dispose(timer, first, second, a, b, identity, transpose, ordered, m)
    return dict(direct=direct, transposed=flipped, rebound=updated, before=start, after=actual, notices=notices)


def _model_types():
    """仅构造空模型，不创建数据库连接、执行查询或读取模型数据。"""
    invalid = QSqlDatabase()
    objects = (QStandardItemModel(), QStringListModel(), QSqlQueryModel(),
               QSqlTableModel(None, invalid), QSqlRelationalTableModel(None, invalid))
    pool = inventory()
    _check(_same(pool.models, objects) and not pool.incomplete and not QSqlDatabase.connectionNames(),
           "模型类型不完整或发生了数据库连接")
    result = sorted(type(x).__name__ for x in pool.models)
    _dispose(*objects)
    return result


def _lifetime():
    """区分包装仍被引用、原生对象已经销毁和清单释放后应正常回收。"""
    m = QDataWidgetMapper()
    ref = weakref.ref(m)
    old = inventory()
    _check(_same(old.mappers, (m,)), "初始对象丢失")
    del m
    collect()
    held = ref() is not None
    del old
    collect()
    released = ref() is None
    _check(held and released and not inventory().mappers, "清单之外仍有持久引用")
    other = QDataWidgetMapper()
    retained = inventory()
    _dispose(other)
    expired = not Shiboken.isValid(retained.mappers[0])
    _check(expired and not inventory().mappers, "已销毁包装仍可使用")
    for n in range(64):
        source = QStandardItemModel(1, 1)
        source.setData(source.index(0, 0), n)
        observer = QDataWidgetMapper()
        observer.setModel(source)
        fresh = inventory()
        _check(not fresh.incomplete and _same(fresh.models, (source,)) and _same(fresh.mappers, (observer,)),
               "模型重建后误复用包装或元对象")
        _dispose(observer, source)
        gone = inventory()
        _check(not gone.incomplete and not gone.models and not gone.mappers, "销毁后清单未清空")
    return dict(heldBySnapshot=held, releasedWithSnapshot=released, nativeDeletionInvalidates=expired,
                reattachments=64)


def _limits():
    """自定义包装只做类型分类，不能调用它们的 getter 补齐关系。"""
    calls = []

    class CustomMapper(QDataWidgetMapper):
        def model(self):
            """若清单错误地访问了自定义方法，保留证据。"""
            calls.append("model")
            return super().model()

    class CustomProxy(QIdentityProxyModel):
        def sourceModel(self):
            """不允许在清单内追踪自定义来源。"""
            calls.append("source")
            return super().sourceModel()

    class Unrelated(QObject):
        def __getattribute__(self, key):
            """未授权对象的普通属性和业务数据均不应被访问。"""
            calls.append("unrelated")
            return super().__getattribute__(key)

    flags = []
    for kind in (Unrelated, CustomMapper, CustomProxy, QConcatenateTablesProxyModel):
        item = kind()
        calls.clear()
        result = inventory()
        _check(not calls and result.incomplete == (kind is not Unrelated)
               and not (result.mappers or result.proxies or result.models), "越过未知对象边界")
        flags.append((kind.__name__, result.incomplete, len(calls)))
        _dispose(item)
    _check(not inventory().incomplete, "失效标志被跨次缓存")
    return flags


def _affinity():
    """外线程对象不返回。由普通后台线程主动申请清单也必须被拒。"""
    thread = QThread()
    foreign = QDataWidgetMapper()
    foreign.moveToThread(thread)
    thread.finished.connect(foreign.deleteLater)
    thread.start()
    try:
        pool = inventory()
        _check(pool.incomplete and not pool.mappers, "来自其它线程的映射器未被隔离")
    finally:
        thread.quit()
        _check(thread.wait(5000), "专用线程未退出")
    _check(not Shiboken.isValid(foreign) and not inventory().incomplete, "线程结束后残留不确定关系")
    with ThreadPoolExecutor(max_workers=1) as executor:
        _check(isinstance(executor.submit(inventory).exception(), RuntimeError), "允许工作线程扫描")
    return dict(foreignExcluded=True, cleared=True, backgroundRejected=True)


def _native_only():
    """已有原生数据但尚未取过其模型包装时，与查询有当前项的标准部件后对照。"""
    combo = QComboBox()
    combo.addItem("synthetic")
    before = inventory()
    _check(combo.count() == 1 and not before.models and not before.incomplete, "未形成原生模型不可见的条件")
    consumers = native_users()
    after = inventory()
    wrapped, = [m for w, m in consumers.links if w is combo]
    _check(type(wrapped) is QStandardItemModel and _same(after.models, (wrapped,))
           and wrapped is combo.model(), "取包装后未能发现")
    result = dict(items=combo.count(), modelsBefore=len(before.models), incompleteBefore=before.incomplete,
                  modelsAfter=len(after.models), actual=type(wrapped).__name__, incompleteUsers=consumers.incomplete)
    _dispose(combo)
    return result


def _empty_combo(mode):
    """无当前项时不调用组合框的模型 getter。另在本次夹具末尾实测原生 getter 是否产生变动。"""
    combo = QComboBox()
    external = QStandardItemModel(1, 1)
    if mode != "empty":
        combo.setModel(external)
        if mode == "deleted":
            _dispose(external)
        else:
            combo.setCurrentIndex(-1)
    _check(combo.currentIndex() == -1, "需要无当前选择的合成组合框")
    events = []

    class Audit(QObject):
        def eventFilter(self, obj, event):
            """核对本件发生的子项变化，不拦截事件。"""
            if event.type() in (QEvent.ChildAdded, QEvent.ChildRemoved):
                events.append(event.type().name)
            return False

    def children():
        """仅在验收侧核对已有原生子模型身份。"""
        return QObject.findChildren(combo, QAbstractItemModel, options=Qt.FindDirectChildrenOnly)

    audit = Audit()
    combo.installEventFilter(audit)
    before = children()
    users = native_users()
    _check(users.incomplete and not any(w is combo for w, _ in users.links)
           and _same(before, children()) and not events, "预检错误地补建了模型或猜测了关系")
    result = dict(mode=mode, initialChildren=len(before), duringScan=events[:], incomplete=users.incomplete)
    # 故意在独立对照中调用生产路径应避开的公开 getter，随后直接销毁本件。
    direct = QComboBox.model(combo)
    result.update(afterGetter=events[:], resultingChildren=len(children()))
    if mode == "deleted":
        _check(not before and events == ["ChildAdded"] and direct.parent() is combo, "未观察到懒创建反例")
    else:
        _check(not events, "普通无选择对照有额外变动")
    combo.removeEventFilter(audit)
    _dispose(audit, combo, external)
    return result


def _views():
    """同一来源由两个独立树和一张经代理转发的表使用，不能合并掉任何视图。"""
    source = QStandardItemModel(3, 2)
    proxy = QIdentityProxyModel()
    proxy.setSourceModel(source)
    a, b, table = QTreeView(), QTreeView(), QTableView()
    a.setModel(source)
    b.setModel(source)
    table.setModel(proxy)
    users = native_users()
    wanted = ((a, source), (b, source), (table, proxy))
    _check(not users.incomplete and all(any(w is obj and m is model for w, m in users.links)
                                      for obj, model in wanted), "没有保留两个树和代理后的表")
    types = sorted(type(w).__name__ for w, _ in users.links)
    _dispose(a, b, table, proxy, source)
    _check(not native_users().links, "已销毁视图被保留")
    return dict(widgets=types, sourceTrees=2, proxyTables=1)


def _unknown_users():
    """未知控件不调用其模型或选择方法。"""
    calls = []

    class SpecialTree(QTreeView):
        def model(self):
            """自定义方法不属于清单契约。"""
            calls.append("tree")
            return super().model()

    class SpecialCombo(QComboBox):
        def currentIndex(self):
            """自定义选择逻辑不应被调用。"""
            calls.append("selection")
            return super().currentIndex()

        def model(self):
            """自定义模型入口不应被调用。"""
            calls.append("combo")
            return super().model()

    tree, combo = SpecialTree(), SpecialCombo()
    calls.clear()
    users = native_users()
    _check(users.incomplete and not calls and not users.links, "调用了未知控件的逻辑")
    _dispose(tree, combo)
    return dict(incomplete=users.incomplete, calls=calls[:])


def _cost():
    """比较无关包装与目标包装的扫描成本。每次重取清单，计时不包含构造和释放夹具。"""
    rows = []
    for kind, count in ((QObject, 0), (QObject, 512), (QObject, 2048), (QObject, 8192),
                        (QStandardItemModel, 64), (QStandardItemModel, 256)):
        objects = [kind() for _ in range(count)]
        warm = inventory()
        _check(not warm.incomplete and len(warm.models) == (count if kind is QStandardItemModel else 0),
               "计时场景不等价")
        times = []
        for _ in range(64):
            start = perf_counter_ns()
            pool = inventory()
            times.append(perf_counter_ns()-start)
        times.sort()
        rows.append(dict(kind=kind.__name__, added=count, scanned=pool.scanned, runs=len(times),
                         medianUs=round(median(times)/1000, 2), p95Us=round(times[ceil(.95*len(times))-1]/1000, 2)))
        del pool, warm, objects
        collect()
    return rows


def main():
    """只使用专用软件离屏进程，不启动界面或外部服务。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software", QT_QUICK_BACKEND="software")
    if QApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("需要专用 Qt 软件离屏进程")
    app = QApplication([])
    _check(app.platformName() == "offscreen" and not QSqlDatabase.connectionNames(), "离屏条件不满足")
    result = dict(platform=app.platformName(), qt=qVersion(), relations=_relations(), models=_model_types(),
                  lifetime=_lifetime(), limits=_limits(), affinity=_affinity(), nativeOnly=_native_only(),
                  combos=[_empty_combo(mode) for mode in ("empty", "unselected", "deleted")],
                  views=_views(), unknownUsers=_unknown_users(), cost=_cost())
    _check(not app.allWindows() and not app.allWidgets() and not QSqlDatabase.connectionNames(),
           "出现未预期的窗口、控件或数据库连接")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
