"""对本进程已存在的 Qt Python 包装做一次只读枚举。清单不代表纯 C++ 对象全集。"""

from dataclasses import dataclass
import os

from PySide6.QtCore import (QAbstractProxyModel, QConcatenateTablesProxyModel, QIdentityProxyModel,
                            QObject, QSortFilterProxyModel, QStringListModel, QThread, QTransposeProxyModel)
from PySide6.QtGui import QGuiApplication, QStandardItemModel
from PySide6.QtSql import QSqlQueryModel, QSqlRelationalTableModel, QSqlTableModel
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QColumnView, QComboBox, QDataWidgetMapper,
                               QHeaderView, QListView, QTableView, QTreeView)
from shiboken6 import Shiboken


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Inventory:
    """一次调用的短期结果。对象顺序不表示身份，使用后应及时释放清单。"""

    mappers: tuple
    proxies: tuple
    models: tuple
    scanned: int
    incomplete: bool


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class NativeUsers:
    """当前标准控件与其直接模型。不保留跨调用的对象引用或授权。"""

    links: tuple
    incomplete: bool


_NATIVE_TYPE = type(QObject)
_UNKNOWN = object()
_RELATIONS = (QDataWidgetMapper, QAbstractProxyModel, QConcatenateTablesProxyModel)
_VIEWS = (QListView, QTreeView, QTableView, QHeaderView, QColumnView)


def _host():
    """限制到自建软件离屏 GUI 主线程。"""
    app = QGuiApplication.instance()
    if (app is None or not issubclass(type(app), QGuiApplication) or not QThread.isMainThread()
            or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or QGuiApplication.platformName() != "offscreen"):
        raise RuntimeError("需要专用 Qt 离屏主线程")
    thread = QThread.currentThread()
    if QObject.thread(app) is not thread:
        raise RuntimeError("当前线程不是应用所属线程")
    return app, thread


def _native(obj, cls, thread):
    """仅对精确标准类核对存活、线程与原生类，不调用未知对象的实例方法。"""
    try:
        return (Shiboken.isValid(obj) and QObject.thread(obj) is thread
                and QObject.metaObject(obj).className() == cls.__name__)
    except (RuntimeError, TypeError):
        return False


def _known_model(cls):
    """只列出可复核的单源代理与终端模型。"""
    return (cls is QIdentityProxyModel or cls is QSortFilterProxyModel or cls is QTransposeProxyModel
            or cls is QStandardItemModel or cls is QStringListModel or cls is QSqlQueryModel
            or cls is QSqlTableModel or cls is QSqlRelationalTableModel)


def native_users():
    """检查既有标准部件的直接模型。没有当前项的组合框可能在调用 model() 时新建模型。"""
    app, thread = _host()
    if not issubclass(type(app), QApplication):
        raise RuntimeError("需要 Qt 部件应用")
    links = []
    incomplete = False
    for owner in QApplication.allWidgets():
        cls = type(owner)
        if not issubclass(cls, (QComboBox, QAbstractItemView)):
            continue
        if ((cls is not QComboBox and not any(cls is kind for kind in _VIEWS))
                or not _native(owner, cls, thread)):
            incomplete = True
            continue
        try:
            if cls is QComboBox:
                if QComboBox.currentIndex(owner) < 0:
                    incomplete = True
                    continue
                model = QComboBox.model(owner)
            else:
                model = QAbstractItemView.model(owner)
        except (RuntimeError, TypeError):
            incomplete = True
            continue
        if model is None and cls is not QComboBox:
            continue
        if not _known_model(type(model)) or not _native(model, type(model), thread):
            incomplete = True
            continue
        links.append((owner, model))
    return NativeUsers(tuple(links), incomplete)


def inventory():
    """每次完整重取包装，只在本次调用内跳过已确认无关的类型，不读取模型或控件内容。"""
    app, thread = _host()
    enumerate_wrappers = getattr(Shiboken, "getAllValidWrappers", None)
    if not callable(enumerate_wrappers):
        raise RuntimeError("当前绑定未提供包装对象清单")
    wrappers = enumerate_wrappers()
    if type(wrappers) is not list:
        raise RuntimeError("无效的绑定对象清单")
    mappers, proxies, models = [], [], []
    seen_app = incomplete = False
    # 只记住本次扫描内每个精确类应归入的类别。对象本身的存活和线程仍须逐个核对。
    groups = {QDataWidgetMapper: mappers, QIdentityProxyModel: proxies, QSortFilterProxyModel: proxies,
              QTransposeProxyModel: proxies, QStandardItemModel: models, QStringListModel: models,
              QSqlQueryModel: models, QSqlTableModel: models, QSqlRelationalTableModel: models}
    previous = target = None
    for obj in wrappers:
        if obj is app:
            seen_app = True
            continue
        cls = type(obj)
        if cls is not previous:
            previous = cls
            # 使用自定义元类时，连哈希或比较类对象也可能触发宿主代码。
            safe = type(cls) is _NATIVE_TYPE
            target = groups.get(cls, _UNKNOWN) if safe else _UNKNOWN
            if target is _UNKNOWN:
                if issubclass(cls, _RELATIONS):
                    incomplete = True
                target = None
                if safe:
                    groups[cls] = None
        if target is None:
            continue
        if not _native(obj, cls, thread):
            incomplete = True
            continue
        target.append(obj)
    if not seen_app:
        raise RuntimeError("绑定对象清单缺少当前应用")
    return Inventory(tuple(mappers), tuple(proxies), tuple(models), len(wrappers), incomplete)
