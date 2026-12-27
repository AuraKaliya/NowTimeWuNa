"""同一离屏进程对比第 22 轮分类、当前分类和仅枚举包装的代价。结果不用于授予写权限。"""

from gc import collect
from math import ceil
from statistics import median
from time import perf_counter_ns
import json
import os

from PySide6.QtCore import (QAbstractProxyModel, QConcatenateTablesProxyModel, QIdentityProxyModel, QObject,
                            QPoint, QRect, QSortFilterProxyModel, QStringListModel, QTimer,
                            QTransposeProxyModel, Qt, SIGNAL, qVersion)
from PySide6.QtGui import QStandardItemModel
from PySide6.QtSql import QSqlQueryModel, QSqlRelationalTableModel, QSqlTableModel
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QDataWidgetMapper, QSlider
from shiboken6 import Shiboken

from .binding_inventory import Inventory, _host, inventory
from .binding_inventory_probe import _check, _dispose, _same


def _reference():
    """固定上轮逐条判断顺序，沿用相同主线程约束。只作为对照，从不执行用户操作。"""
    app, thread = _host()
    wrappers = Shiboken.getAllValidWrappers()
    if type(wrappers) is not list or not any(x is app for x in wrappers):
        raise RuntimeError("缺失当前应用")
    mappers, proxies, models = [], [], []
    incomplete = False
    for obj in wrappers:
        cls = type(obj)
        if cls is QDataWidgetMapper:
            target = mappers
        elif cls is QIdentityProxyModel or cls is QSortFilterProxyModel or cls is QTransposeProxyModel:
            target = proxies
        elif (cls is QStandardItemModel or cls is QStringListModel or cls is QSqlQueryModel
              or cls is QSqlTableModel or cls is QSqlRelationalTableModel):
            target = models
        elif issubclass(cls, (QDataWidgetMapper, QAbstractProxyModel, QConcatenateTablesProxyModel)):
            incomplete = True
            continue
        else:
            continue
        try:
            if (not Shiboken.isValid(obj) or QObject.thread(obj) is not thread
                    or QObject.metaObject(obj).className() != cls.__name__):
                incomplete = True
                continue
        except (RuntimeError, TypeError):
            incomplete = True
            continue
        target.append(obj)
    return Inventory(tuple(mappers), tuple(proxies), tuple(models), len(wrappers), incomplete)


def _compare():
    """在同一组仍存活的对象上核对每个类别的身份和未知标志，不按枚举顺序比较。"""
    previous, current = _reference(), inventory()
    _check(previous.incomplete == current.incomplete and _same(previous.mappers, current.mappers)
           and _same(previous.proxies, current.proxies) and _same(previous.models, current.models),
           "两种实现发现的实际对象或覆盖状态不一致")
    return current


def _freshness():
    """没有事件轮转，计时缓存仍可能漏掉新增的无父级映射器和监听。"""
    target = QSlider()
    source = QStandardItemModel(2, 1)
    for i in range(2):
        source.setData(source.index(i, 0), 70)
    first = QDataWidgetMapper()
    first.setModel(source)
    first.addMapping(target, 0)
    first.toFirst()
    signal = QSignalSpy(first.currentIndexChanged)
    frozen = _compare()
    extra = QDataWidgetMapper()
    extra.setModel(source)
    extra.addMapping(target, 0)
    extra.setCurrentIndex(1)
    current = _compare()
    _check(len(frozen.mappers) == 1 and _same(current.mappers, (first, extra))
           and all(m.parent() is None and m.mappedSection(target) == 0 for m in current.mappers),
           "静默增加映射器未被发现")
    _dispose(extra)
    _check(not Shiboken.isValid(extra) and _same(_compare().mappers, (first,)), "过期对象未清理")

    def evidence():
        """把即时行号、属性作用位置与信号计数和类型清单分开检查。"""
        scan = _compare()
        _check(_same(scan.mappers, (first,)), "映射器数量不符")
        return (first.currentIndex(), first.mappedSection(target), bytes(first.mappedPropertyName(target)).decode(),
                source.receivers(SIGNAL("dataChanged(QModelIndex,QModelIndex,QList<int>)")))

    original = evidence()
    first.removeMapping(target)
    first.addMapping(target, 0, b"maximum")
    changed = evidence()
    first.removeMapping(target)
    first.addMapping(target, 0)
    restored = evidence()
    _check(original == restored and changed[2] == "maximum" and original[2] == "value"
           and signal.isValid() and signal.count() == 0, "未形成同对象无切行通知的重绑")
    connection = source.dataChanged.connect(lambda *_: None)
    listener = evidence()
    QObject.disconnect(connection)
    _check(listener[-1] == original[-1]+1 and evidence() == original, "未检测到新连接或还原")
    result = dict(oldCount=len(frozen.mappers), freshCount=len(current.mappers), oldNativeExpired=True,
                  original=original, rebound=changed, restored=restored, lateListener=listener,
                  currentIndexSignals=signal.count())
    _dispose(first, source, target)
    return result


def _opaque():
    """自定义元类可能把哈希和相等判断实现为业务回调。分类阶段不能触发这些回调。"""
    calls = []

    class Meta(type(QObject)):
        def __hash__(cls):
            """见证自定义类哈希。"""
            calls.append("hash")
            return type.__hash__(cls)

        def __eq__(cls, other):
            """见证自定义类比较。"""
            calls.append("equal")
            return cls is other

    class Unknown(QObject, metaclass=Meta):
        pass

    class Derived(QIdentityProxyModel):
        pass

    objects = [Unknown(), QObject(), Unknown(), Derived()]
    calls.clear()
    scan = _compare()
    _check(scan.incomplete and not scan.proxies and not calls, "执行了自定义元类或漏过未知代理")
    result = dict(callbacks=calls[:], incomplete=scan.incomplete)
    _dispose(*objects)
    _check(not _compare().incomplete, "未知关系跨调用残留")
    return result


def _timings(name, kinds, count):
    """只统计扫描和释放短期结果的时间。夹具与一致性判断均在计时区外。"""
    objects = [kinds[i % len(kinds)]() for i in range(count)]
    warm = _compare()
    _check(not warm.incomplete, "测试对象类型不符")
    methods = (("previous", _reference), ("current", inventory), ("enumerateOnly", Shiboken.getAllValidWrappers))
    samples = {k: [] for k, _ in methods}
    for i in range(60):
        shift = i % len(methods)
        for key, action in methods[shift:]+methods[:shift]:
            start = perf_counter_ns()
            action()
            samples[key].append(perf_counter_ns()-start)
    metrics = dict(kind=name, added=count, scanned=warm.scanned, runs=60)
    for key, values in samples.items():
        metrics[key] = dict(medianUs=round(median(values)/1000, 2),
                            p95Us=round(sorted(values)[ceil(.95*len(values))-1]/1000, 2))
    metrics["speedup"] = round(median(samples["previous"])/median(samples["current"]), 2)
    _check(_compare().scanned >= count, "比较期间对象丢失")
    del objects, warm
    collect()
    return metrics


def main():
    """只在无实际窗口的独立软件进程运行。"""
    if QApplication.instance() or os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("请在专用离屏进程中运行")
    app = QApplication([])
    _check(app.platformName() == "offscreen", "平台不匹配")
    cases = (("QObject", (QObject,), (0, 512, 2048, 8192)),
             ("mixed", (QObject, QTimer, QPoint, QRect), (512, 2048, 8192)),
             ("models", (QStandardItemModel,), (64, 256)), ("mappers", (QDataWidgetMapper,), (64, 256)))
    result = dict(platform=app.platformName(), qt=qVersion(), freshness=_freshness(), opaque=_opaque(),
                  timings=[_timings(name, kinds, size) for name, kinds, sizes in cases for size in sizes])
    _check(not app.allWidgets() and not app.allWindows(), "意外创建或残留控件")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
