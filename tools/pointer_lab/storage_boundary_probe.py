"""同结构合成作品、Qt 原生事务与多位读者。仅合法离屏测试入口，绝不接收用户文件。"""

from contextlib import closing, contextmanager
import json
import os
import sqlite3

from PySide6.QtCore import (QEvent, QIdentityProxyModel, QSortFilterProxyModel, QTransposeProxyModel,
                            Qt, qVersion)
from PySide6.QtSql import QSqlDatabase, QSqlQuery
from PySide6.QtWidgets import QApplication, QDial, QScrollBar, QSlider, QWidget

from .cell_gesture_probe import _map, _table
from .cell_store import Cell, Refused, _identifier, require, temporary_work
from .form_context_probe import _path, _primary, _PHASES
from .native_slot import _check
from .slot_probe import _environment
from .storage_boundary import detached, discover
from .tool_process import ToolProcess, _ENV


def _schema(work, names, field, mode):
    """两份同结构文件。数据相同、主键不连续，各表的主键和目标列位置不同。"""
    with closing(sqlite3.connect(work.path, isolation_level=None, timeout=0)) as conn:
        _check(conn.execute("PRAGMA journal_mode="+mode).fetchone() == (mode,), "日志模式")
        for i, table in enumerate(names):
            columns = ["编号 INTEGER PRIMARY KEY", "邻格 INTEGER", f"{field} INTEGER"]
            if i:
                columns.reverse()
            conn.execute(f"CREATE TABLE {table} ({','.join(columns)})")
            conn.executemany(f"INSERT INTO {table}(编号,邻格,{field}) VALUES(?,?,?)",
                             [(-7, 99, 620), (46, 88, 620), (103, 77, 620)])
    work.open()


@contextmanager
def _connection(work, name):
    """Qt 连接与模型均单独创建、释放。应用代码和检查器不共用驱动构造钩子。"""
    db = QSqlDatabase.addDatabase("QSQLITE", name)
    db.setDatabaseName(str(work.path))
    db.setConnectOptions("QSQLITE_BUSY_TIMEOUT=0")
    _check(db.open(), "Qt 打开失败")
    try:
        yield db
    finally:
        db.close()


def _value(db, sql):
    """直接走原驱动 SELECT 取得原始记录，不读取事务执行器的判断结果。"""
    q = QSqlQuery(db)
    _check(q.exec(sql) and q.next(), "原驱动查询失败")
    return q.value(0)


def _trace(db, work, auth, models, tools):
    """在同一同步时点取四组读数，分别代表写入端、另一连接、模型缓存和界面。"""
    sql = [f"SELECT {c.field} FROM {c.table} WHERE 编号={c.key}" for c in auth]
    with closing(sqlite3.connect(work.path.as_uri()+"?mode=ro", uri=True, timeout=0)) as ext:
        ext.execute("BEGIN")
        disk = [ext.execute(s).fetchone()[0] for s in sql]
    return dict(driver=[_value(db, s) for s in sql], disk=disk,
                models=[m.index(i, m.fieldIndex(c.field)).data() for i, (m, c) in enumerate(zip(models, auth))],
                editors=[w.value() for w in tools])


def _host_transaction(boundary, works, auth, db, models, tools, cancel):
    """仅由自建宿主进行真实写入。授权来自原始夹具，不接受发现结果自行扩大权限。"""
    owner = works[1]
    # 同值的其它连接也能给出相同快照。进入事务前锁定真实的驱动、模型及编辑器身份。
    boundary.recheck(works, owner, auth)
    require(len(models) == len(tools) == len(boundary.endpoints)
            and all(db.driver() is e.revision.driver and m is e.binding.source() and w is e.widget()
                    for m, w, e in zip(models, tools, boundary.endpoints)), "wrong_connection")
    db = boundary.endpoints[0].binding.source().database()
    expected = [677, 801]
    startup = _trace(db, owner, auth, models, tools)
    _check(all(x == [620, 620] for x in startup.values()), "起始缓存不同步")
    boundary.recheck(works, owner, auth)
    q = QSqlQuery(db)
    require(q.exec("BEGIN IMMEDIATE"), "busy")
    active = True
    traces = [startup]
    try:
        boundary.recheck(works, owner, auth)
        for i, (end, cell) in enumerate(zip(boundary.endpoints, auth, strict=True)):
            key = _identifier(end.revision.key)
            require(q.prepare(f"UPDATE OR ABORT main.{_identifier(cell.table)} SET {_identifier(cell.field)}=? "
                              f"WHERE {key}=? AND {_identifier(cell.field)}=?"), "prepare")
            for v in (expected[i], cell.key, end.value):
                q.addBindValue(v)
            require(q.exec() and q.numRowsAffected() == 1, "write")
            q.finish()
            row = _trace(db, owner, auth, models, tools)
            _check(row["driver"] == expected[:i+1]+[620]*(1-i)
                   and all(row[k] == [620, 620] for k in ("disk", "models", "editors")), "提交前读数")
            traces.append(row)
        require(db.rollback() if cancel else db.commit(), "finish")
        active = False
    finally:
        q.finish()
        if active:
            _check(db.rollback(), "回滚失败")
    values = [620, 620] if cancel else expected
    traces.append(_trace(db, owner, auth, models, tools))
    _check(traces[-1] == dict(driver=values, disk=values, models=[620, 620], editors=[620, 620]), "落盘后缓存")
    for i, model in enumerate(models):
        _check(model.selectRow(i), "原生刷新失败")
        row = _trace(db, owner, auth, models, tools)
        cache = values[:i+1]+[620]*(1-i)
        _check(row == dict(driver=values, disk=values, models=cache, editors=cache), "缓存逐行重读")
        traces.append(row)
    return traces


def _branch_trial(boundary, works, auth, db, models, tools, case):
    """主端保持原模型及驱动不变。每个临时值和撤回后都从四个入口独立轮询。"""
    work = works[1]
    frames = []
    starting = _trace(db, work, auth, models, tools)
    with detached(boundary, works, work, auth) as branch:
        for tick in range(9):
            if tick == 4:
                branch.reset()
            else:
                branch.preview(tick % 2, 621+tick*8)
            if tick == 8 and case in ("peer", "renew"):
                # 与第一个目标同一行，但写入另一个字段。不能被预演分支阻塞。
                model = models[0]
                _check(model.setData(model.index(0, model.fieldIndex("邻格")), 411), "用户提交失败")
            if tick == 8 and case == "user":
                model = models[1]
                _check(model.setData(model.index(1, model.fieldIndex(auth[1].field)), 711), "目标接管失败")
            seen = _trace(db, work, auth, models, tools)
            original = [620, 711 if case == "user" and tick == 8 else 620]
            _check(all(v == original for v in seen.values()), "主端读到预演或用户动作丢失")
            draft = branch.values()
            _check((draft == [620, 620]) == (tick == 4), "临时写入和撤回状态错误")
            frames.append(dict(draft=draft, **seen))
        if case in ("peer", "user", "renew"):
            prior = branch.values()
            for reason in (("external_change", "source_stale", "interrupted"), ("expired",)):
                try:
                    branch.preview(0, 617)
                except Refused as exc:
                    _check(str(exc) in reason and prior == branch.values(), "旧预演资格复活")
                else:
                    raise AssertionError("原件变化后继续预演")
        branch.reset()
        _check(branch.values() == starting["disk"], "预演初值改变")
        frames.append(dict(draft=branch.values(), **_trace(db, work, auth, models, tools)))
    for operation in (branch.values, branch.reset, lambda: branch.preview(0, 92)):
        try:
            operation()
        except Refused as exc:
            _check(str(exc) == "draft_scope", "分支释放异常")
        else:
            raise AssertionError("分支释放后仍可操作")
    return frames


def _motion(proc, primary, tools, models, db, scope, auth):
    """原端按住期间，从两条真实路径发现目标，工作进程的输出只进入内存分支。"""
    root = primary.window()
    start = _path(primary, 1)[0]
    moves = [start + type(start)(5*i, 0) for i in range(1, 11)]
    paths = [_path(tool, -1) for tool in tools]
    if proc is None:
        # 不加载第二路，逐个用窗口的原生分发建立独立基准。
        owner = [_primary(primary, "down", start)]
        owner += [_primary(primary, "move", p) for p in moves]
        owner.append(_primary(primary, "up", moves[-1]))
        solo = [[_primary(w, phase, p)[0] for phase, p in zip(_PHASES, path, strict=True)]
                for w, path in zip(tools, paths, strict=True)]
        return owner, solo

    bound = discover(tuple(p[0] for p in paths), scope)
    require(tuple(e.cell for e in bound.endpoints) == auth, "scope")
    frames = []
    owner = [_primary(primary, "down", start)]
    held = _environment()
    try:
        with detached(bound, scope, scope[1], auth) as fork:
            for i, path in enumerate(paths):
                editor = bound.endpoints[i].widget()
                key = proc.start(editor, editor.mapFrom(root, path[0]))
                _check(key is not None, "独立工具启动失败")
                try:
                    for phase, pt in zip(_PHASES, path, strict=True):
                        owner.append(_primary(primary, "move", moves[len(frames)]))
                        value = (proc.advance(key, "sample") if phase == "down"
                                 else proc.advance(key, phase, editor.mapFrom(root, pt)))
                        fork.preview(i, value)
                        observed = _trace(db, scope[1], auth, models, tools)
                        _check(all(v == [620, 620] for v in observed.values()), "预演越界")
                        _check(primary.isSliderDown() and held == _environment(), "原端输入受影响")
                        frames.append(dict(value=value, draft=fork.values(), **observed))
                finally:
                    proc.advance(key, "cancel")
            fork.cancel()
            _check(fork.values() == [620, 620], "临时值未撤回")
    finally:
        owner.append(_primary(primary, "up", moves[-1]))
    return dict(owner=owner, frames=frames, result="isolated", relation=bound.relation)


def _drive(case, layout, pair, works, dbs, names, field, root, cleanup, proc):
    """目标值和布局以外的名字只给构造器及验收器。发现阶段输入不传目标工作文件及授权格。"""
    db, other = dbs
    auth = (Cell(names[0], -7, field), Cell(names[1], 46, field))
    primary = QSlider(Qt.Horizontal, root)
    primary.setGeometry(28, 220, 250, 36)
    primary.setValue(34)
    models, tools = [], []
    for side, c in enumerate(auth):
        model = _table(other if side and case in ("different_connection", "different_work", "unauthorized") else db, c.table)
        cleanup.append(model)
        models.append(model)
        target = model.index(side, model.fieldIndex(field))
        current = model
        if layout:
            for cls in (QSortFilterProxyModel, QTransposeProxyModel if layout == 2 else QIdentityProxyModel):
                proxy = cls()
                proxy.setSourceModel(current)
                if cls is QSortFilterProxyModel:
                    proxy.sort(model.fieldIndex("编号"), Qt.DescendingOrder)
                target = proxy.mapFromSource(target)
                cleanup.append(proxy)
                current = proxy
        editor = (QSlider, QDial, QScrollBar)[(layout+side)%3](root)
        editor.setOrientation(Qt.Horizontal)
        editor.setRange(0, 1000)
        editor.setGeometry(28 + 400*(1-side if pair else side), 31, 280, 136 if type(editor) is QDial else 58)
        cleanup.append(_map(editor, current, target.row(), target.column(), layout == 2))
        tools.append(editor)
    root.show()
    QApplication.processEvents()
    primary.setFocus()
    if case == "motion":
        return _motion(proc, primary, tools, models, db, works, auth)
    points = tuple(t.mapTo(root, t.rect().center()) for t in tools)
    scope = works[1:] if case == "unauthorized" else works
    if case == "hidden":
        hidden = QSlider(root)
        hidden.setRange(0, 1000)
        hidden.hide()
        cleanup.append(_map(hidden, models[0], 0, models[0].fieldIndex("邻格")))
        hidden.setValue(903)
    if case == "duplicate":
        points = (points[0], points[0])
    if case == "restricted":
        q = QSqlQuery(db)
        _check(q.exec("PRAGMA query_only=ON"), "无法建立只读对照")
    if case == "trigger":
        q = QSqlQuery(db)
        _check(q.exec(f"CREATE TRIGGER linked AFTER UPDATE OF {field} ON {names[1]} "
                      f"BEGIN UPDATE {names[0]} SET 邻格=11; END"), "触发器对照失败")
    report = dict(case=case, layout=layout)
    try:
        b = discover(points, scope)
        _check(tuple(e.cell for e in b.endpoints) == auth, "发现错格")
        _check(all(e.binding.source() is models[i] for i, e in enumerate(b.endpoints)), "模型错误")
        _check(all(e.work is works[0 if case == "different_work" and i else 1]
                   for i, e in enumerate(b.endpoints)), "文件错误")
        report.update(relation=b.relation, tables=[x.cell.table for x in b.endpoints],
                      addresses=[[x.revision.key, x.cell.key, x.cell.field] for x in b.endpoints])
        if case in ("editor_aba", "mapping_aba", "focus_aba", "revoked"):
            with detached(b, scope, works[1], auth) as fork:
                fork.preview(0, 686)
                if case == "editor_aba":
                    tools[0].setValue(680)
                    tools[0].setValue(620)
                elif case == "mapping_aba":
                    mapper = b.endpoints[1].binding.mapper()
                    index = mapper.currentIndex()
                    mapper.setCurrentIndex((index+1)%3)
                    mapper.setCurrentIndex(index)
                elif case == "focus_aba":
                    tools[1].setFocus()
                    primary.setFocus()
                else:
                    fork.cancel()
                fork.preview(1, 771)
                raise AssertionError("旧预演资格复活")
        if case in ("draft_only", "peer", "user", "renew"):
            report["frames"] = _branch_trial(b, works, auth, db, models, tools, case)
            if case == "renew":
                # 旧票必须先拒绝。另一次独立的宿主授权仅允许原来的两格。
                try:
                    b.recheck(scope, works[1], auth)
                except Refused as e:
                    _check(str(e) == "source_stale", "旧授权未按历史失效")
                    report["invalidated"] = str(e)
                else:
                    raise AssertionError("旧票仍然可用")
                b = discover(points, scope)
            elif case == "draft_only":
                b.recheck(scope, works[1], auth)
                report["result"] = "private_reset"
        if case == "aba":
            with closing(sqlite3.connect(works[1].path, isolation_level=None, timeout=0)) as writer:
                for v in (317, 620):
                    writer.execute(f"UPDATE {names[0]} SET {field}=? WHERE 编号=-7", (v,))
        if case == "retarget":
            mapper = b.endpoints[0].binding.mapper()
            mapper.setCurrentIndex((mapper.currentIndex()+1)%3)
        if case == "draft":
            tools[1].setValue(725)
        if case == "busy":
            _check(db.transaction(), "无法开启用户原生事务")
        if case == "alias":
            cleanup.append(_table(other, names[0]))
        b.recheck(scope, works[1], auth[::-1] if case == "wrong_grant" else auth)
        if case in ("commit", "cancel", "renew", "busy", "wrong_connection"):
            writer = other if case == "wrong_connection" else db
            report["trace"] = _host_transaction(b, scope, auth, writer, models, tools, case == "cancel")
            report["result"] = "cancelled" if case == "cancel" else "committed"
    except Refused as e:
        report["result"] = str(e)
    if case == "busy":
        _check(db.rollback(), "用户事务被结束")
    if case == "hidden":
        _check(hidden.value() == 903, "草稿被覆盖")
    if case == "draft":
        _check(tools[1].value() == 725, "用户接管丢失")
    _check(primary.value() == 34 and primary.hasFocus(), "焦点改变")
    for work in works:
        with closing(sqlite3.connect(work.path.as_uri()+"?mode=ro", uri=True, timeout=0)) as file:
            for i, c in enumerate(auth):
                records = file.execute(f"SELECT 编号,邻格,{c.field} FROM {c.table} ORDER BY 编号").fetchall()
                want = [(-7, 99, 620), (46, 88, 620), (103, 77, 620)]
                if case in ("peer", "renew") and i == 0 and work is works[1]:
                    want[0] = (-7, 411, 620)
                if case == "user" and i == 1 and work is works[1]:
                    want[1] = (46, 88, 711)
                if case in ("commit", "renew") and work is works[1]:
                    want[i] = (*want[i][:2], (677, 801)[i])
                _check(records == want, (case, records))
    return report


def _trial(case, layout, mode, proc=None):
    """只创建本次合成文件。按先销毁绑定和模型、再关闭数据库的顺序清理。"""
    names = ("甲_"+str(layout), "乙_"+str(3-layout)) if mode == "wal" else ("left_values", "right_values")
    field = "投影" if mode == "wal" else "variation"
    with temporary_work() as first, temporary_work() as other:
        for file in (first, other):
            _schema(file, names, field, mode)
        cleanup = []
        try:
            with (_connection(first, "bound") as db,
                  _connection(other if case in ("different_work", "unauthorized", "wrong_connection")
                              else first, "sibling") as peer):
                root = QWidget()
                root.resize(830, 280)
                try:
                    return _drive(case, layout, mode == "wal", (other, first), (db, peer), names, field,
                                  root, cleanup, proc)
                finally:
                    root.close()
                    for obj in (*reversed(cleanup), root):
                        obj.deleteLater()
                    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        finally:
            db = peer = None
            for name in ("bound", "sibling"):
                QSqlDatabase.removeDatabase(name)


def run():
    """两种日志和三类代理路径等条件交叉变化，单独验收受理、发布与实际持久化。"""
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in _ENV.items()), "需要专用离屏环境")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "禁用真实桌面")
    expected = {
        "commit": "committed", "cancel": "cancelled", "draft_only": "private_reset",
        "peer": "source_stale", "user": "external_change", "renew": "committed",
        "different_connection": "different_connection", "different_work": "different_work",
        "wrong_connection": "wrong_connection",
        "editor_aba": "interrupted", "mapping_aba": "interrupted", "focus_aba": "interrupted",
        "revoked": "expired",
        "busy": "busy", "aba": "external_change", "draft": "source_stale", "wrong_grant": "scope",
        "unauthorized": "file_scope", "retarget": "rebound", "restricted": "read_only",
        "trigger": "schema_effect", "duplicate": "duplicate", "hidden": "coupled", "alias": "shared_table",
    }
    runs = []
    for mode in ("wal", "delete"):
        for layout in range(3):
            for case, outcome in expected.items():
                result = _trial(case, layout, mode)
                _check(result.get("result") == outcome, (result, outcome))
                _check(not QSqlDatabase.connectionNames() and not app.allWindows(), "资源未释放")
                result["mode"] = mode
                runs.append(result)
    motions = []
    with ToolProcess() as proc:
        for mode in ("delete", "wal"):
            for layout in range(3):
                result = _trial("motion", layout, mode, proc)
                owner, solo = _trial("motion", layout, mode)
                _check(result["owner"] == owner, "主端偏离单路")
                _check([f["value"] for f in result["frames"]] == solo[0]+solo[1], "工具轨迹偏离单路")
                _check(not QSqlDatabase.connectionNames() and not app.allWindows(), "资源未释放")
                motions.append(dict(mode=mode, layout=layout, reference=solo, **result))
    return dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                runs=runs, motions=motions)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
