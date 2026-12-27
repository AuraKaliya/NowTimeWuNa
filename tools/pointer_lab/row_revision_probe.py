"""原生提交与待提交手势交错。逐格检查，外部写入、未知历史和撤回接管分别反证。"""

from contextlib import closing
import json
import os
import sqlite3

from PySide6.QtCore import QEvent, Qt, qVersion
from PySide6.QtSql import QSqlDatabase
from PySide6.QtWidgets import QApplication, QDial, QScrollBar, QSlider

from .async_tool import AsyncTool
from .cell_gesture import CellGesture
from .cell_gesture_probe import _ROWS, _path, _read, _reference, _scene, _sql, _table, _wait
from .cell_store import Cell, Refused, _scalar, temporary_work
from .native_slot import _check


def _overlap(pool, layout, kind, variant):
    """同一行的非目标格与另外两行轮流真实提交，覆盖松手在途和已发布待撤回时间段。"""
    _, (points, states) = _reference(kind, layout, variant)
    with _scene(True, layout, kind, variant) as (root, a, b, model, left, right, auth, work):
        expected = [list(row) for row in _ROWS]
        other = 2-variant
        gesture = CellGesture(points[0], tool=b, authorized=auth, process=pool, work=work)
        trace = []

        def verify():
            """每次从独立文件连接、现有模型及左右控件三处读取结果。"""
            rows = _read(model, work)
            _check(rows == tuple(map(tuple, expected)), ("原件", rows, expected))
            _check(all(model.index(i, j).data(Qt.EditRole) == v for i, r in enumerate(rows)
                       for j, v in enumerate(r)), "模型缓存不符")
            _check(a.hasFocus() and a.value() == expected[1][1] and b.value() == expected[0][1+variant],
                   "焦点或控件值不符")
            trace.append(rows)

        def user(row, col, value):
            """只走原模型编辑入口，包含另一列先改动又改回的历史。"""
            _check(model.setData(model.index(row, col), value), "原端写入失败")
            expected[row][col] = value
            verify()

        try:
            ticket = gesture.begin()
            _check(ticket and gesture.move(ticket, points[1]), "不能预演")
            user(1, 1, 429)
            user(0, other, 918)
            user(0, other, 700)
            _check(gesture.move(ticket, points[2]) and gesture.move(ticket, points[3])
                   and gesture.finish(ticket, points[4]), "不能排队")
            user(2, 2, 103)
            user(0, other, 551)
            user(1, 1, 341)
            _wait(lambda: gesture.status != "pending")
            _check(gesture.status == "file_verified", gesture.status)
            expected[0][1+variant] = states[-1][0]
            verify()
            user(0, other, 884)
            user(1, 1, 211)
            user(2, 1, 783)
            _check(gesture.undo(ticket) == "reversed", gesture.status)
            expected[0][1+variant] = 700
            verify()
            _check(gesture.undo(ticket) == "blocked", "旧票复用")
            _check(model.select(), "无法重载")
            verify()
            return dict(kind=kind.__name__, layout=layout, variant=variant, trace=trace)
        finally:
            gesture.close()


def _foreign(work, target):
    """在独立的另一写连接改动。即使另一列的当前值可以读出，也未获得这段历史。"""
    with closing(sqlite3.connect(work.path, isolation_level=None, timeout=0)) as foreign:
        if target:
            old = foreign.execute("SELECT angle FROM layers WHERE token=7").fetchone()[0]
            foreign.execute("UPDATE layers SET angle=155 WHERE token=7")
            foreign.execute("UPDATE layers SET angle=? WHERE token=7", (old,))
        else:
            foreign.execute("UPDATE layers SET depth=101 WHERE token=95")


def _challenge(model, work, mode):
    """同连接未通告更新、外部提交、同格接管和回滚过的操作不能冒充可解释的单格改动。"""
    db = model.database()
    if mode == "takeover":
        index = model.index(0, 1)
        old = index.data(Qt.EditRole)
        _check(model.setData(index, 791) and model.setData(index, old), "同格接管失败")
    elif mode == "key":
        _check(model.setData(model.index(1, 0), 42), "改键失败")
    elif mode == "unannounced":
        _sql(db, "UPDATE layers SET depth=341 WHERE token=95")
    elif mode == "untracked":
        _sql(db, "UPDATE layers SET depth=341 WHERE token=95")
        _check(model.selectRow(2), "整行重载失败")
    elif mode == "hidden":
        old = model.index(0, 1).data(Qt.EditRole)
        _sql(db, "UPDATE layers SET angle=615 WHERE token=7")
        _sql(db, f"UPDATE layers SET angle={old} WHERE token=7")
    elif mode == "rollback":
        _sql(db, "BEGIN IMMEDIATE")
        _sql(db, "UPDATE layers SET angle=357 WHERE token=7")
        _sql(db, "ROLLBACK")
    elif mode == "schema":
        _sql(db, "CREATE INDEX order_by_depth ON layers(depth)")
    elif mode == "outside":
        _foreign(work, False)
    elif mode == "external_aba":
        _foreign(work, True)
    elif mode in ("reopen", "during_edit", "during_update"):
        hook = model.dataChanged if mode == "during_edit" else model.beforeUpdate

        def reopen(*_):
            """驱动对象可保持不变。用原连接关闭重开抹去可见的宿主计数。"""
            if mode != "reopen":
                hook.disconnect(reopen)
            _foreign(work, True)
            db.close()
            _check(db.open(), "重开失败")

        if mode == "reopen":
            reopen()
        else:
            hook.connect(reopen)
    elif mode == "noise":
        index = model.index(1, 1)
        model.dataChanged.emit(index, index, [])
    elif mode == "muted":
        model.blockSignals(True)
        try:
            _check(model.setData(model.index(1, 1), 281), "静默写入失败")
        finally:
            model.blockSignals(False)
    else:
        raise AssertionError(mode)
    # 再跟一次正确的非目标更改，不能借此掩盖之前未解释的变动。
    _check(model.setData(model.index(1, 1), 601), "后续原端写入失败")


def _reject(pool, mode, undo):
    """在提交或撤回前制造冲突。已有用户数据不动，结果不明时不进行重试。"""
    with _scene(True, 1) as (_, a, b, model, left, right, auth, work):
        p = _path(b, -1)
        g = CellGesture(p[0], tool=b, authorized=auth, process=pool, work=work)
        try:
            ticket = g.begin()
            _check(ticket and g.move(ticket, p[1]) and g.finish(ticket, p[4]), "未入队")
            if undo:
                _wait(lambda: g.status != "pending")
                _check(g.status == "file_verified", g.status)
            _challenge(model, work, mode)
            expected = _read(model, work)
            if undo:
                _check(g.undo(ticket) == "blocked", "冲突后仍撤回")
            _wait(lambda: g.status != "pending")
            _check(g.status in ("external_change", "interrupted", "unproven_change", "update_hook")
                   and g.undo(ticket) == "blocked", (mode, g.status))
            _check(expected == _read(model, work) and expected[1][1] == 601
                   and a.value() == 601 and a.hasFocus(), "冲突后覆盖原端")
            return g.status
        finally:
            g.close()


def _stale(pool):
    """建立资格前，另一行已和数据库不一致，不能拿缓存冒充完整原件。"""
    with _scene(True, 0) as (_, a, b, source, left, right, auth, work):
        _foreign(work, False)
        try:
            g = CellGesture(_path(b, -1)[0], tool=b, authorized=auth, process=pool, work=work)
        except Refused as exc:
            _check(str(exc) == "source_stale", str(exc))
            return str(exc)
        g.close()
        raise AssertionError("未发现旧缓存")


def _rollback(mode, disabled=False):
    """小页面、低缓存下复现唯一列的替换语义，直接回读所有行，禁止依赖回滚返回值。"""
    with temporary_work() as work:
        rows = [(i, i+700, i+23) for i in range(60)]
        with closing(sqlite3.connect(work.path, timeout=0)) as db:
            db.execute("PRAGMA page_size=512")
            db.execute("CREATE TABLE shapes (id INTEGER PRIMARY KEY, x INTEGER UNIQUE ON CONFLICT REPLACE, "
                       "y INTEGER CHECK (y >= 0))")
            db.executemany("INSERT INTO shapes VALUES (?,?,?)", rows)
            db.commit()
        qt = QSqlDatabase.addDatabase("QSQLITE", "collision")
        qt.setConnectOptions("QSQLITE_BUSY_TIMEOUT=0")
        qt.setDatabaseName(str(work.path))
        _check(qt.open() and _scalar(qt, "PRAGMA journal_mode="+mode) == mode, "配置失败")
        _sql(qt, "PRAGMA cache_size=2")
        if disabled:
            _sql(qt, "PRAGMA ignore_check_constraints=ON")
        work.open()
        source = _table(qt, "shapes")
        try:
            cell = Cell("shapes", 0, "y" if disabled else "x")
            before, _ = work.baseline(cell, rows[0][2] if disabled else 700)
            try:
                if disabled:
                    work.publish(source, cell, rows[0][2], -1, before)
                else:
                    work.publish(source, cell, 700, 759, before)
            except Refused as exc:
                result = str(exc)
            else:
                raise AssertionError("未拒绝不符合约束的写入")
            _check(_scalar(qt, "PRAGMA ignore_check_constraints") == int(disabled), "改变了宿主约束")
            _check(_read(source, work) == tuple(rows), "其它行受到破坏")
            return result
        finally:
            source.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            qt.close()
            del qt
            QSqlDatabase.removeDatabase("collision")


def main():
    """只在自建软件离屏应用验证，测试结束检查连接和异步进程退出。"""
    env = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QSG_RHI_BACKEND="software",
               QML_DISABLE_DISK_CACHE="1")
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in env.items()), "仅限离屏")
    app = QApplication([])
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "软件离屏环境不符")
    app.setQuitOnLastWindowClosed(False)
    pool = AsyncTool.shared()
    done = []
    pool.stopped.connect(lambda: done.append(True))
    try:
        matrix = [_overlap(pool, layout, kind, variant) for layout in range(3)
                  for kind in (QSlider, QScrollBar, QDial) for variant in (0, 1)]
        conflicts = [{mode: _reject(pool, mode, undo) for mode in (
            "takeover", "key", "unannounced", "untracked", "hidden", "rollback", "schema",
            "outside", "external_aba", "noise", "muted", "reopen", "during_edit", "during_update")}
                     for undo in (False, True)]
        rollback = {mode: _rollback(mode) for mode in ("off", "memory", "delete", "wal")}
        rollback["ignore_check"] = _rollback("wal", True)
        stale = _stale(pool)
    finally:
        pool.close()
        _wait(lambda: done)
    _check(not app.allWindows() and not app.mouseButtons() and not QSqlDatabase.connectionNames()
           and not pool.stats["callback_errors"] and pool.stats["starts"] == pool.stats["exits"], "资源泄漏")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          matrix=matrix, conflicts=conflicts, stale=stale, rollback=rollback,
                          stats=pool.stats), allow_nan=False))


if __name__ == "__main__":
    main()
