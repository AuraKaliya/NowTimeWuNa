"""对本进程已存在的 Qt Python 包装做一次只读枚举。清单不代表纯 C++ 对象全集。"""

from dataclasses import dataclass
import os

from PySide6.QtCore import (QAbstractProxyModel, QConcatenateTablesProxyModel, QIdentityProxyModel,
                            QObject, QSortFilterProxyModel, QStringListModel, QThread, QTransposeProxyModel)
from PySide6.QtGui import QGuiApplication, QStandardItemModel
from PySide6.QtSql import QSqlQueryModel, QSqlRelationalTableModel, QSqlTableModel
from PySide6.QtWidgets import QDataWidgetMapper
from shiboken6 import Shiboken


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Inventory:
    """一次调用的短期结果。对象顺序不表示身份，使用后应及时释放清单。"""

    mappers: tuple
    proxies: tuple
    models: tuple
    scanned: int
    incomplete: bool


def inventory():
    """只在自建离屏主线程核对包装类型、存活、线程及原生类型，不读取模型或控件内容。"""
    app = QGuiApplication.instance()
    if (app is None or not issubclass(type(app), QGuiApplication) or not QThread.isMainThread()
            or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or QGuiApplication.platformName() != "offscreen"):
        raise RuntimeError("需要专用 Qt 离屏主线程")
    thread = QThread.currentThread()
    if QObject.thread(app) is not thread:
        raise RuntimeError("当前线程不是应用所属线程")
    enumerate_wrappers = getattr(Shiboken, "getAllValidWrappers", None)
    if not callable(enumerate_wrappers):
        raise RuntimeError("当前绑定未提供包装对象清单")
    wrappers = enumerate_wrappers()
    if type(wrappers) is not list or not any(x is app for x in wrappers):
        raise RuntimeError("绑定对象清单缺少当前应用")
    mappers, proxies, models = [], [], []
    incomplete = False
    for obj in wrappers:
        # 只比较实际包装类，避免从未知实例求值、取属性或调用其自定义逻辑。
        cls = type(obj)
        if cls is QDataWidgetMapper:
            target = mappers
        elif cls is QIdentityProxyModel or cls is QSortFilterProxyModel or cls is QTransposeProxyModel:
            target = proxies
        elif (cls is QStandardItemModel or cls is QStringListModel or cls is QSqlQueryModel
              or cls is QSqlTableModel or cls is QSqlRelationalTableModel):
            target = models
        elif issubclass(cls, (QDataWidgetMapper, QAbstractProxyModel, QConcatenateTablesProxyModel)):
            # 自定义映射器、未知代理与多源代理不能当成单源关系继续遍历。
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
