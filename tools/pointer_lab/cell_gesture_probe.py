"""真实 Qt 映射与 SQLite 作品验收。只用内存表单、临时文件和离屏原生输入。"""

from contextlib import closing, contextmanager
import gc
from weakref import ref
import json
import os
import sqlite3
from time import monotonic

from PySide6.QtCore import (QEvent, QIdentityProxyModel, QPoint, QSortFilterProxyModel, QTransposeProxyModel,
                            Qt, qVersion)
from PySide6.QtGui import QStandardItemModel
from PySide6.QtSql import QSqlDatabase, QSqlQuery, QSqlTableModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDataWidgetMapper, QDial, QListView, QScrollBar,
                               QSlider, QWidget)

from .async_tool import AsyncTool
from .cell_binding import resolve
from .cell_gesture import CellGesture
from .cell_store import Cell, Refused, temporary_work
from .form_context import inspect_point
from .form_context_probe import _path, _primary
from .native_slot import _check, _state


# 两个单元格故意同值。位置和列名由验收夹具决定，接入器不能使用这些常量。
_ROWS = ((7, 700, 700), (38, 250, 670), (95, 376, 723))
_NAMES = (("layers", "token", "angle", "depth"), ("布局数据", "项号", "半径", "宽度"))


def _wait(fn):
    """仅验收方等待实际结果。业务发出动作后不能嵌套启动事件循环。"""
    limit = monotonic()+8
    while not fn():
        _check(monotonic() < limit, "异步结果未到达")
        QTest.qWait(3)


def _db_setup(work, names):
    """按既有常规结构生成无额外版本字段的临时文件。"""
    name, key, x, y = names
    with closing(sqlite3.connect(work.path, timeout=0)) as db:
        _check(db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",), "缺少并发读取条件")
        db.execute(f'CREATE TABLE "{name}" ("{key}" INTEGER PRIMARY KEY, "{x}" INTEGER, "{y}" INTEGER)')
        db.executemany(f'INSERT INTO "{name}" VALUES (?,?,?)', _ROWS)
        db.commit()
    work.open()


def _map(editor, model, row, col, vertical=False):
    """映射器不设父级。调用方持有宿主原本的对象，不把它们作为接入参数。"""
    m = QDataWidgetMapper()
    m.setModel(model)
    m.setSubmitPolicy(m.SubmitPolicy.ManualSubmit)
    m.setOrientation(Qt.Vertical if vertical else Qt.Horizontal)
    m.addMapping(editor, row if vertical else col)
    m.setCurrentIndex(col if vertical else row)
    return m


def _table(db, name):
    """原生表格模型，只用标准表和现有字段。"""
    source = QSqlTableModel(None, db)
    source.setTable(name)
    source.setEditStrategy(source.EditStrategy.OnFieldChange)
    _check(source.select(), "原始表加载失败")
    return source


@contextmanager
def _scene(sql, layout, kind=QSlider, variant=0):
    """原端按正常顺序编辑第二行，次端经过反序和可选转置，两个起始行号可完全不同。"""
    with temporary_work() as file:
        names = _NAMES[variant]
        if sql:
            _db_setup(file, names)
            db = QSqlDatabase.addDatabase("QSQLITE", "fixture")
            db.setConnectOptions("QSQLITE_BUSY_TIMEOUT=0")
            db.setDatabaseName(str(file.path))
            _check(db.open(), "Qt 打开失败")
            model = _table(db, names[0])
        else:
            model = QStandardItemModel(3, 3)
            for r, values in enumerate(_ROWS):
                for c, v in enumerate(values):
                    _check(model.setData(model.index(r, c), v), "普通单元格加载失败")
        root = QWidget()
        root.resize(896, 292)
        a = QSlider(Qt.Horizontal, root)
        a.setRange(0, 1000)
        a.setGeometry(30, 20, 360, 50)
        b = kind(root)
        b.setRange(0, 1000)
        b.setOrientation(Qt.Horizontal)
        b.setGeometry(438, 25, 178 if kind is QDial else 374, 178 if kind is QDial else 44)
        models = [model]
        dest = model.index(0, variant+1)
        for layer in ((), (QSortFilterProxyModel, QIdentityProxyModel),
                      (QSortFilterProxyModel, QTransposeProxyModel))[layout]:
            proxy = layer()
            proxy.setSourceModel(models[-1])
            if type(proxy) is QSortFilterProxyModel:
                proxy.sort(0, Qt.DescendingOrder)
            models.append(proxy)
            dest = proxy.mapFromSource(dest)
        left = _map(a, model, 1, 1)
        right = _map(b, models[-1], dest.row(), dest.column(), layout == 2)
        root.show()
        app = QApplication.instance()
        app.processEvents()
        a.setFocus()
        auth = Cell(names[0], 7, names[variant+2]) if sql else model.index(0, variant+1)
        try:
            _check((a.value(), b.value()) == (250, 700), "起点不符")
            yield root, a, b, model, left, right, auth, file if sql else None
        finally:
            root.close()
            for obj in [left, right, *reversed(models), root]:
                obj.deleteLater()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            if sql:
                db.close()
                del db
                QSqlDatabase.removeDatabase("fixture")
            _check(not app.allWindows() and not app.mouseButtons(), "残留离屏手势")


def _read(model, work):
    """独立验收不使用待测实现的快照。SQLite 每次从新的只读文件连接装入。"""
    if work:
        with closing(sqlite3.connect(work.path.as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
            table = db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY rowid").fetchone()[0]
            return tuple(db.execute(f'SELECT * FROM "{table}" ORDER BY 1'))
    return tuple(tuple(model.index(r, c).data(Qt.EditRole) for c in range(3)) for r in range(3))


def _reference(kind, layout, variant):
    """只由无第二路的原生窗口收件生成基准。"""
    with _scene(False, layout, kind, variant) as (_, a, b, *_):
        result = []
        for w, side in ((a, 1), (b, -1)):
            points = _path(w, side)
            states = [_primary(w, phase, p) for phase, p in zip(("down", "move", "move", "move", "up"), points, strict=True)]
            result.append((points, states))
        return result


def _drive(pool, sql, layout, kind, variant, cancel):
    """终点入队后用户继续，次端结果异步到达。整个过程中保护原端未提交值。"""
    (pa, sa), (pb, sb) = _reference(kind, layout, variant)
    with _scene(sql, layout, kind, variant) as (_, a, b, model, left, right, auth, work):
        _check(inspect_point(pb[0]).status == "mapped", "纯属性路径漏掉无父级绑定")
        gesture = CellGesture(pb[0], tool=b, authorized=auth, process=pool, work=work)
        binding = gesture.binding
        capture = [list(row) for row in _ROWS]
        trace = []

        def persist(i):
            """用户原端仍按住时，真实提交另一行。原模型刷新也不能打断输入状态。"""
            _check(model.setData(model.index(1, 1), a.value()), "原端写入失败")
            capture[1][1] = a.value()
            _check(_state(a) == sa[i] and a.hasFocus(), "原端状态偏离单路")

        def observe(phase):
            """逐步核对源数据、界面值和用户的按住状态。"""
            rows = _read(model, work)
            _check(rows == tuple(map(tuple, capture)) and b.value() == capture[0][1+variant],
                   (phase, rows, capture, _state(b)))
            trace.append(dict(phase=phase, user=_state(a), peer=b.value(), preview=gesture.preview, rows=rows))

        _check(_primary(a, "down", pa[0]) == sa[0], "主端按下")
        try:
            t = gesture.begin()
            _check(t is not None, gesture.status)
            _check(gesture.move(t, pb[1]), "移动未入队")
            _wait(lambda:gesture.preview == sb[1][0] or gesture.status != "preview")
            _check(gesture.preview == sb[1][0], ("预演", gesture.status, gesture.preview))
            _check(_primary(a, "move", pa[1]) == sa[1], "主端未保持")
            persist(1)
            observe("overlap")
            _check(gesture.move(t, pb[2]) and gesture.move(t, pb[3]) and gesture.finish(t, pb[4]), "终点未入队")
            _check(gesture.status == "pending", "排队被误报完成")
            if cancel:
                _check(gesture.cancel(t), "已排队的松手无法取消")
            _check(_primary(a, "move", pa[2]) == sa[2], "主端未续拖")
            persist(2)
            _wait(lambda:gesture.status != "pending")
            expected = "cancelled" if cancel else "file_verified" if sql else "cell_verified"
            _check(gesture.status == expected, (expected, gesture.status))
            if not cancel:
                capture[0][1+variant] = sb[-1][0]
            _check(_state(a) == sa[2], "发布改写了用户手势")
            observe("cancelled" if cancel else "verified")
            right.revert()
            _check(b.value() == capture[0][1+variant], "刷新原映射后结果丢失")
            _check(_primary(a, "move", pa[3]) == sa[3], "主端无法继续")
            persist(3)
            if not cancel:
                _check(gesture.undo(t) == "reversed", ("无法独立撤回", gesture.status))
                capture[0][1+variant] = 700
            _check(gesture.undo(t) == "blocked" and not gesture.finish(t, pb[-1]), "旧票被复用")
            observe("preserved")
        finally:
            released = _primary(a, "up", pa[-1])
            gesture.close()
        _check(released == sa[-1] and model.setData(model.index(1, 1), a.value()), "原端独立提交失败")
        capture[1][1] = a.value()
        observe("continued")
        if sql:
            _check(model.select() and model.index(1, 1).data() == a.value(), "重新装入作品失败")
        return dict(kind=kind.__name__, store="sqlite" if sql else "item", variant=variant, layout=layout,
                    mapping=binding.indices, vertical=binding.vertical, status=expected, trace=trace)


def _sql(db, statement):
    """只执行本探针的固定夹具语句。"""
    q = QSqlQuery(db)
    _check(q.exec(statement), "无法建立 SQL 对照")
    q.finish()


def _guards(pool):
    """查找错位、同值、别名、晚到的观察者、用户改口与数据库级副作用。"""
    results = {}
    for mode in ("same_value", "same_table", "alias", "temp", "read_only", "trigger", "pending_model", "hook",
                 "sibling", "wrong", "proxy", "owner", "late_view", "rebind", "listener", "takeover",
                 "aba", "queued_cancel", "lock", "changed", "sql_undo", "late_alias", "unknown_source",
                 "undo", "owner_draft"):
        sql = mode in ("same_value", "same_table", "alias", "temp", "read_only", "trigger", "pending_model", "hook",
                       "sibling", "late_alias", "lock", "changed", "sql_undo", "owner_draft")
        with _scene(sql, 1) as (root, a, b, model, left, right, auth, work):
            cleanup, calls = [], []
            ctx = writer = None
            p = _path(b, -1)
            key = "blocked"
            before = None
            try:
                if mode == "wrong":
                    auth = model.index(0, 2)
                elif mode == "same_value":
                    auth = Cell(auth.table, auth.key, "depth")
                elif mode in ("same_table", "alias"):
                    other = _table(model.database(), '"layers"' if mode == "alias" else "layers")
                    cleanup.append(other)
                elif mode == "temp":
                    _sql(model.database(), "CREATE TEMP TABLE layers AS SELECT * FROM main.layers")
                elif mode == "read_only":
                    _sql(model.database(), "PRAGMA query_only=ON")
                elif mode == "trigger":
                    _sql(model.database(), "CREATE TRIGGER ripple AFTER UPDATE ON layers BEGIN "
                                          "UPDATE layers SET depth=999 WHERE token=95; END")
                elif mode == "hook":
                    model.beforeUpdate.connect(lambda *_: calls.append(1))
                elif mode == "pending_model":
                    model.setEditStrategy(model.EditStrategy.OnManualSubmit)
                elif mode in ("sibling", "owner"):
                    # SQL 刷新覆盖同一行的相邻列，普通模型的另一个编辑器直接映到同一格。
                    shadow = QSlider(Qt.Horizontal, root)
                    shadow.setRange(0, 1000)
                    shadow.setGeometry(25, 160, 220, 48)
                    shadow.show()
                    other = _map(shadow, model, 0, 2 if mode == "sibling" else 1)
                    cleanup.append(other)
                    shadow.setValue(915)
                elif mode == "proxy":
                    side = QIdentityProxyModel()
                    side.setSourceModel(model)
                    cleanup.append(side)
                elif mode == "unknown_source":
                    extra = _map(b, model, 0, 1)
                    cleanup.append(extra)
                before = _read(model, work)
                ctx = CellGesture(p[0], tool=b, authorized=auth, process=pool, work=work)
                t = ctx.begin()
                _check(t is not None and ctx.move(t, p[1]) and ctx.finish(t, p[4]), (mode, ctx.status))
                if mode == "late_view":
                    view = QListView(root)
                    view.setModel(model)
                elif mode == "late_alias":
                    other = _table(model.database(), "layers")
                    cleanup.append(other)
                elif mode == "listener":
                    model.itemChanged.connect(lambda *_: calls.append(1))
                elif mode == "rebind":
                    right.setCurrentIndex(1)
                    right.setCurrentIndex(2)
                elif mode == "aba":
                    model.setData(model.index(0, 1), 301)
                    model.setData(model.index(0, 1), 700)
                elif mode == "takeover":
                    _primary(b, "down", p[0])
                    _primary(b, "up", p[1])
                elif mode == "queued_cancel":
                    _check(ctx.cancel(t), "取消未生效")
                elif mode == "lock":
                    writer = sqlite3.connect(work.path, isolation_level=None, timeout=0)
                    writer.execute("BEGIN IMMEDIATE")
                elif mode in ("changed", "sql_undo"):
                    if mode == "sql_undo":
                        _wait(lambda:ctx.status != "pending")
                        _check(ctx.status == "file_verified", ctx.status)
                        before = _read(model, work)
                    val = before[0][1]
                    with closing(sqlite3.connect(work.path, isolation_level=None, timeout=0)) as writer:
                        writer.execute("UPDATE layers SET angle=113 WHERE token=7")
                        writer.execute("UPDATE layers SET angle=? WHERE token=7", (val,))
                    if mode == "sql_undo":
                        _check(ctx.undo(t) == "blocked", "外部改回后旧票仍能撤回")
                elif mode == "undo":
                    _wait(lambda:ctx.status != "pending")
                    _check(ctx.status == "cell_verified", "普通单元格未写入")
                    model.setData(model.index(0, 1), 405)
                    before = _read(model, work)
                    _check(ctx.undo(t) == "blocked", "用户接管后仍能撤回")
                elif mode == "owner_draft":
                    # 同一行的另一份未提交编辑，没有触发原件更新。
                    shadow = QSlider(Qt.Horizontal, root)
                    shadow.setRange(0, 1000)
                    other = _map(shadow, model, 0, 2)
                    cleanup.append(other)
                    shadow.setValue(915)
                _wait(lambda:ctx.status != "pending")
                key = ctx.status
            except Refused as exc:
                key = str(exc)
            finally:
                if mode == "lock" and writer is not None:
                    writer.close()
                if ctx:
                    ctx.close()
                for obj in cleanup:
                    obj.deleteLater()
                QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            _check(not calls and _read(model, work) == before and key not in ("pending", "cell_verified", "file_verified",
                   "uncertain", "ready", "preview"), (mode, key, calls))
            if mode in ("sibling", "owner", "owner_draft"):
                _check(shadow.value() == 915, "覆盖未提交编辑")
            results[mode] = key
    return results


def _original(pool):
    """复现前轮无父级映射的 700 起点。用实际一次移动产生终值，独立从源重载。"""
    with _scene(False, 0) as (root, a, b, model, left, right, auth, _):
        b.resize(500, 60)
        p = _path(b, -1)[0]
        q = p+QPoint(55, 0)
        ctrl = inspect_point(p)
        _check(ctrl.status == "mapped" and right.parent() is None and model.parent() is None, "没有发现树外映射")
        g = CellGesture(p, tool=b, authorized=auth, process=pool)
        t = g.begin()
        _check(t and g.move(t, q) and g.finish(t, q), "未开始")
        _wait(lambda:g.status != "pending")
        _check(g.status == "cell_verified", g.status)
        result = [b.value(), auth.data()]
        right.revert()
        restored = [b.value(), auth.data()]
        _check(result == restored and result[0] == result[1] and result[0] != 700, "重载结果丢失")
        _check(g.undo(t) == "reversed" and b.value() == auth.data() == 700, "无法独立撤回")
        return dict(attribute=ctrl.status, written=result, refreshed=restored, undone=[b.value(), auth.data()])


def _dispose(pool):
    """队列不得强引用已被上层丢弃的控制器，也不能在其销毁后偷偷发布。"""
    count = 0
    for sql in (False, True):
        with _scene(sql, 0) as (_, a, b, model, left, right, auth, work):
            path = _path(b, -1)
            g = CellGesture(path[0], tool=b, authorized=auth, process=pool, work=work)
            t = g.begin()
            _check(t and g.move(t, path[2]) and g.finish(t, path[-1]), "取消前提错误")
            weak = ref(g)
            del g
            gc.collect()
            _check(weak() is None and not pool.active(t), "操作方已退出，队列仍保持写入资格")
            # 让下一笔完整往返，强制上一笔排队消息有机会抵达。
            other = CellGesture(path[0], tool=b, authorized=auth, process=pool, work=work)
            new = other.begin()
            _wait(lambda: other.preview is not None or other.status != "preview")
            _check(new and other.cancel(new) and b.value() == 700 and _read(model, work) == _ROWS, "迟到回写")
            count += 1
    return count


def main():
    """独立进程只接收公开工具配置，旧票迟到、取消和用户操作均独立验收。"""
    env = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QSG_RHI_BACKEND="software",
               QML_DISABLE_DISK_CACHE="1")
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in env.items()), "仅限离屏")
    app = QApplication([])
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "软件离屏环境不符")
    app.setQuitOnLastWindowClosed(False)
    pool = AsyncTool.shared()
    done = []
    pool.stopped.connect(lambda:done.append(True))
    try:
        original = _original(pool)
        matrix = [_drive(pool, sql, layout, kind, variant, cancel) for sql in (False, True)
                  for layout in (0, 1, 2) for kind in (QSlider, QDial, QScrollBar)
                  for variant in (0, 1) for cancel in (False, True)]
        guards = _guards(pool)
        disposed = _dispose(pool)
    finally:
        pool.close()
        _wait(lambda:done)
    _check(not app.allWindows() and not app.mouseButtons() and not QSqlDatabase.connectionNames()
           and not pool.stats["callback_errors"] and pool.stats["starts"] == pool.stats["exits"], "资源泄漏")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          original=original, matrix=matrix, guards=guards, disposed=disposed, stats=pool.stats), allow_nan=False))


if __name__ == "__main__":
    main()
