"""仅在自建临时 SQLite 作品上试验。授权绑定到文件身份、真实表、主键值与列。"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from PySide6.QtCore import QThread
from PySide6.QtSql import QSqlDriver, QSqlQuery
from PySide6.QtWidgets import QApplication


_TMP = Path(__file__).resolve().parents[2] / "build" / "tmp"
_FACTORY = object()


class Refused(Exception):
    """未获准尝试写入。由调用层决定是否需要重新发现。"""


def require(condition, reason):
    """范围、证据或引用不满足时拒绝，禁用优化仍保留约束。"""
    if not condition:
        raise Refused(reason)


def _identifier(text):
    """只引用已从数据库元数据核对的名称，所有业务值都用参数传递。"""
    return '"' + text.replace('"', '""') + '"'


def _identity(path):
    """同一路径被新文件取代时不能继承旧的写权限。"""
    stat = path.stat()
    return stat.st_dev, stat.st_ino


@dataclass(frozen=True)
class Cell:
    """实际存储坐标，与界面行列和显示文本无关。"""

    table: str
    key: int
    field: str


def _scalar(db, sql):
    """在宿主当前连接只读查询一项实际状态。"""
    q = QSqlQuery(db)
    require(q.exec(sql) and q.next(), "connection")
    return q.value(0)


class WorkFile:
    """只接受专用临时工作区签发的文件，外部不能传入任意数据库路径。"""

    def __init__(self, path, factory):
        require(factory is _FACTORY, "scope")
        self.path = path
        self.identity = _identity(path)
        self.db = None

    def open(self):
        """在合成宿主建表后打开独立连接。预览期间不占用任何事务。"""
        require(self.db is None and self._live(), "scope")
        self.db = self._connect("ro")
        self.db.execute("PRAGMA foreign_keys=ON")

    def _connect(self, access):
        """使用只对本文件有效的连接，锁冲突立即让行，绝不等待主端。"""
        db = sqlite3.connect(self.path.as_uri()+"?mode="+access, uri=True, timeout=0, isolation_level=None)
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        return db

    def _live(self):
        """文件仍是当前申请的本地普通文件。"""
        return (self.path.resolve() == self.path and self.path.parent == _TMP and not self.path.is_symlink()
                and _identity(self.path) == self.identity)

    def matches(self, model):
        """Qt 数据库连接要指向本文件，不能按表名匹配另一份作品。"""
        db = model.database()
        require(self.db is not None and self._live() and db.isOpen() and db.driverName() == "QSQLITE",
                "file_scope")
        require(_scalar(db, "PRAGMA busy_timeout") == 0, "would_wait")
        # 必须读取实际写连接。关闭回滚日志时 rollback 返回成功也可能已经丢失其它行。
        require(_scalar(db, "PRAGMA main.journal_mode") in ("wal", "delete", "persist", "truncate"),
                "journal_unsafe")
        require(not _scalar(db, "PRAGMA query_only") and "QSQLITE_OPEN_READONLY" not in db.connectOptions(), "read_only")
        require(_scalar(db, "PRAGMA ignore_check_constraints") == 0, "constraints_disabled")
        require(not db.driver().subscribedToNotifications(), "notifications")
        q = QSqlQuery(db)
        require(q.exec("PRAGMA database_list") and q.next() and q.value(1) == "main", "file_scope")
        opened = q.value(2)
        require(not q.next() and type(opened) is str and Path(opened).is_absolute(), "namespace")
        require(os.path.samefile(opened, db.databaseName()), "connection_changed")
        if not os.path.samefile(opened, self.path):
            return False
        # 区分真正的原生表查询与同表别名、拼接查询或已被替换的查询。无需解析任意 SQL。
        require(self.db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=?",
                                (model.tableName(),)).fetchone(), "table_name")
        generated = db.driver().sqlStatement(QSqlDriver.SelectStatement, model.tableName(), model.record(), False)
        require(generated and model.query().lastQuery() == generated, "query")
        return True

    def version(self):
        """只在同一条长存活连接上比较 data_version，外部写回原值也要失效。"""
        require(self.db is not None and self._live(), "scope")
        return self.db.execute("PRAGMA main.data_version").fetchone()[0], self.db.total_changes

    def _schema(self, cell):
        """识别小型平表。排除触发器、外键联动、生成列和存在不明别名的结构。"""
        db = self.db
        require(type(cell) is Cell and type(cell.key) is int, "identity")
        require(not db.execute("SELECT 1 FROM main.sqlite_schema WHERE type IN ('view','trigger')").fetchone(),
                "schema_effect")
        tables = db.execute("PRAGMA main.table_list").fetchall()
        require(len(tables) <= 32 and any(t[1] == cell.table and t[2] == "table" for t in tables), "schema")
        for _, name, kind, *_ in tables:
            require(kind == "table" and not db.execute("SELECT 1 FROM pragma_foreign_key_list(?)", (name,)).fetchone(),
                    "schema_effect")
        cols = db.execute("SELECT name,type,pk,hidden FROM pragma_table_xinfo(?) ORDER BY cid",
                          (cell.table,)).fetchall()
        keys = [k for k, (_, _, pk, _) in enumerate(cols) if pk]
        require(1 < len(cols) <= 32 and len(keys) == 1 and all(not c[3] and c[1] == "INTEGER" for c in cols),
                "schema")
        names = [c[0] for c in cols]
        require(cell.field in names and cell.field != names[keys[0]], "key")
        return keys[0], names.index(cell.field), names

    def _snapshot(self, db, table, key):
        """有界读取所有已授权表行，用于独立计算变更集合。超限不推断唯一。"""
        rows = db.execute(f"SELECT * FROM {_identifier(table)} ORDER BY {_identifier(key)} LIMIT 513").fetchall()
        require(0 < len(rows) <= 512 and all(type(v) is int for row in rows for v in row), "coverage")
        return rows

    def baseline(self, cell, observed):
        """在预览前把 Qt 模型给出的键、列和数值与独立连接的原件逐一核实。"""
        version = self.version()
        pk, column, names = self._schema(cell)
        rows = self._snapshot(self.db, cell.table, names[pk])
        require([r[column] for r in rows if r[pk] == cell.key] == [observed]
                and version == self.version(), "source_stale")
        return version, names[pk]

    def publish(self, source, cell, expected, new, version, *, revision=None):
        """原 Qt 连接短事务更新。独立连接只读，不能越过宿主的真实只读限制。"""
        require(type(expected) is int and type(new) is int and -(2**31) <= new < 2**31
                and expected != new, "unchanged")
        require(self.matches(source) and source.tableName() == cell.table, "file_scope")
        require(version == self.version(), "external_change")
        db = source.database()
        # 只有成功取得自己的写事务后才有资格提交或回滚。
        q = QSqlQuery(db)
        require(q.exec("BEGIN IMMEDIATE"), "store_unavailable")
        committed = False
        try:
            require(version == self.version(), "external_change")
            pk, column, names = self._schema(cell)
            before = self._snapshot(self.db, cell.table, names[pk])
            if revision is not None:
                require(revision.cell == cell and revision.work is self, "scope")
                revision.locked(db, version, before)
            wanted = [r[:column]+(new,)+r[column+1:] if r[pk] == cell.key else r for r in before]
            require([r[column] for r in before if r[pk] == cell.key] == [expected], "conflict")
            table, field, key = map(_identifier, (cell.table, cell.field, names[pk]))
            count = _scalar(db, "SELECT total_changes()")
            # 覆盖列定义的 ON CONFLICT REPLACE，不能为了写一格而替换另一条记录。
            require(q.prepare(f"UPDATE OR ABORT main.{table} SET {field}=? WHERE {key}=? AND {field}=?"),
                    "prepare")
            for val in (new, cell.key, expected):
                q.addBindValue(val)
            require(q.exec() and q.numRowsAffected() == 1
                    and _scalar(db, "SELECT total_changes()") == count+1, "write_rejected")
            # 变更尚未公开时在同一事务内对照真实行集，不能仅凭受影响行数验收。
            require(q.exec(f"SELECT * FROM main.{table} ORDER BY {key} LIMIT 513"), "verify")
            after = []
            while q.next():
                after.append(tuple(q.value(i) for i in range(len(names))))
            q.finish()
            require(after == wanted, "rolled_back")
            require(db.commit(), "commit_failed")
            committed = True
            current = self.version()
            with closing(self._connect("ro")) as check:
                require(current != version and self._snapshot(check, cell.table, names[pk]) == wanted
                        and self.version() == current, "uncertain")
            if revision is not None:
                revision.committed(db, current, wanted)
            return "stored", current
        except (OSError, RuntimeError, sqlite3.Error, Refused) as exc:
            if committed:
                return "uncertain", None
            if isinstance(exc, Refused):
                raise
            raise Refused("store_unavailable") from exc
        finally:
            q.finish()
            if not committed and not db.rollback():
                raise Refused("uncertain")


@contextmanager
def temporary_work():
    """本实验只处理一次性工程内合成作品。宿主连接由调用方先关闭。"""
    app = QApplication.instance()
    require(type(app) is QApplication and app.platformName() == "offscreen"
            and app.thread() == QThread.currentThread() and _TMP.is_dir() and _TMP.resolve() == _TMP, "scope")
    with NamedTemporaryFile(dir=_TMP, prefix="cell-", suffix=".sqlite3", delete=False) as f:
        work = WorkFile(Path(f.name), _FACTORY)
    try:
        yield work
    finally:
        if work.db is not None:
            work.db.close()
            work.db = None
        if work._live():
            # 最后一个连接为只读时，SQLite 可能仍保留 WAL 和共享内存。
            # 所有夹具连接已关闭，只清理这次独占随机文件的原生日志。
            for suffix in ("-shm", "-wal", "-journal", ""):
                item = work.path.with_name(work.path.name + suffix)
                if item.exists():
                    require(item.parent == _TMP and item.is_file() and not item.is_symlink()
                            and item.resolve() == item, "cleanup")
                    item.unlink()
