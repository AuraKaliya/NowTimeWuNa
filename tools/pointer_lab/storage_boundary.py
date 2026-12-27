"""从合成离屏 Qt 控件发现可共同提交的原生连接候选。发现本身不提供事务或写入权。"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import sqlite3
from pathlib import Path
from weakref import ref

from PySide6.QtCore import QObject, QPoint
from PySide6.QtWidgets import QApplication
from PySide6.QtSql import QSqlDriver, QSqlQueryModel, QSqlTableModel
from shiboken6 import isValid

from .binding_inventory import inventory
from .cell_binding import Binding, _resolve, _walk, check_target
from .cell_store import Cell, WorkFile, _identifier, require
from .form_context import _hit, _tool_status
from .row_revision import RowRevision


@dataclass(frozen=True, eq=False)
class Endpoint:
    """控件命中、代理链、真键、来源连接与实际上屏值都须保持一致。"""

    point: tuple
    widget: ref
    binding: Binding
    work: WorkFile
    revision: RowRevision
    value: int
    signature: tuple

    @property
    def cell(self):
        """只报告原件中的主键与字段，拒绝按视觉索引定位。"""
        return self.binding.cell


@dataclass(frozen=True, eq=False)
class Boundary:
    """shared_driver 仅说明共用同一事务入口，不能证明所有读者同时刷新。"""

    endpoints: tuple[Endpoint, ...]
    relation: str

    def recheck(self, readable, owner, cells):
        """仅校验调用者独立签发的原文件及各格授权。重新发现证据，不自动接受新映射。"""
        self._check(readable, owner, cells, {})

    def _check(self, readable, owner, cells, watches):
        """只扣除本次预演实际建立的控件监听，不信任额外连接。"""
        require(self.relation == "shared_driver", self.relation)
        require(type(cells) is tuple and len(cells) == len(self.endpoints), "scope")
        for cell, end in zip(cells, self.endpoints, strict=True):
            require(type(cell) is Cell and type(cell.key) is int and type(cell.field) is str
                    and type(cell.table) is str and cell == end.cell and owner is end.work, "scope")
        fresh = _discover(tuple(QPoint(*e.point) for e in self.endpoints), readable, watches)
        require(fresh.relation == self.relation, "rebound")
        for before, after, auth in zip(self.endpoints, fresh.endpoints, cells, strict=True):
            require(before.work is after.work and before.binding.same(after.binding)
                    and before.widget() is after.widget()
                    and before.value == after.value and before.signature == after.signature, "rebound")
            before.revision.check(before.binding.source())
            check_target(before.widget(), before.binding, auth, owner, watches.get(before.widget()))


def _match(model, readable):
    """先限制在已获准的工程内临时文件，再通过驱动实际打开的数据库和原始查询核实。"""
    db = model.database()
    require(db.isOpen() and db.driverName() == "QSQLITE" and db.databaseName(), "connection")
    matches = [work for work in readable if Path(db.databaseName()) == work.path]
    require(len(matches) == 1 and matches[0].matches(model), "file_scope")
    require(db.driver().hasFeature(QSqlDriver.DriverFeature.Transactions), "unsupported")
    return matches[0]


def discover(points, readable):
    """输入只有命中点与可完整读取的合成文件集合。清单顺序不能决定作品归属。"""
    return _discover(points, readable, {})


def _discover(points, readable, watches):
    """沿原生模型与代理表逐个核对，保留同文件不同连接的区别。"""
    require(type(points) is tuple and 2 <= len(points) <= 8
            and all(type(p) is QPoint for p in points), "points")
    require(type(readable) is tuple and 1 <= len(readable) <= 8
            and all(type(w) is WorkFile and w.db is not None for w in readable), "file_scope")
    require(len({w.identity for w in readable}) == len(readable), "ambiguous_file")
    scan = inventory()
    require(not scan.incomplete, "unknown")
    sources = {}
    for model in scan.models:
        if isinstance(model, QSqlQueryModel):
            require(type(model) is QSqlTableModel, "unknown_query")
            sources[model] = _match(model, readable)
    endpoints = []
    for point in points:
        hit = _hit(point, lambda w: _tool_status(w, watches.get(w)))
        require(hit is not None, "miss")
        require(hit.status == "ready", hit.status)
        candidates = [m for m in scan.mappers if m.mappedSection(hit.tool) >= 0]
        require(len(candidates) == 1, "ambiguous")
        models, _ = _walk(candidates[0].model())
        source = models[-1]
        require(type(source) is QSqlTableModel and source in sources and isValid(source), "unsupported")
        work = sources[source]
        # 单格定位沿用已有的代理双向核验与数据库表名、主键和实际查询检查。
        binding = _resolve(hit.tool, work, scan)
        require(binding.source() is source and binding.cell is not None, "rebound")
        require(all(e.work is not work or e.cell != binding.cell for e in endpoints), "duplicate")
        revision = RowRevision(work, source, binding.cell, hit.initial)
        endpoints.append(Endpoint(point.toTuple(), ref(hit.tool), binding, work, revision, hit.initial, hit.signature))
    first = endpoints[0]
    if any(e.work is not first.work for e in endpoints):
        relation = "different_work"
    elif any(e.revision.driver is not first.revision.driver for e in endpoints):
        relation = "different_connection"
    else:
        relation = "shared_driver"
    for end in endpoints:
        end.revision.check(end.binding.source())
    return Boundary(tuple(endpoints), relation)


def _bounded_copy(work, destination):
    """只复制获准的主文件。遇忙立即停止，最多复制 2 MiB，不让影子表吞掉大工程。"""
    source = work.db
    size = source.execute("PRAGMA main.page_size").fetchone()[0]
    limit = (2*1024*1024)//size
    require(0 < source.execute("PRAGMA main.page_count").fetchone()[0] <= limit, "coverage")

    def progress(status, remaining, total):
        """原生备份报告锁冲突时立即退出，不等待或改变主端已有事务。"""
        require(status in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE) and total <= limit, "copy")

    source.backup(destination, pages=limit, progress=progress, sleep=0)


class _Draft:
    """本端只暴露已授权格，原件绝不作为更新连接。退出后所有临时值失效。"""

    def __init__(self, db, ends, recheck):
        """仅持有副本和本次只读复查，不持有任何原件写入函数。"""
        self._db = db
        self._recheck = recheck
        self._stale = False
        self._ends = ends

    def _sql(self, i):
        """表和列只来自观察到的真实模型元数据，数值和键由参数携带。"""
        require(self._db is not None and type(i) is int and 0 <= i < len(self._ends), "draft_scope")
        end = self._ends[i]
        return (_identifier(end.cell.table), _identifier(end.cell.field),
                _identifier(end.revision.key), end.cell.key)

    def preview(self, i, value):
        """预演一格，尊重 SQLite 自身的约束，不修改用户使用的数据库或 Qt 模型。"""
        table, field, key, number = self._sql(i)
        require(not self._stale, "expired")
        self._stale = True
        self._recheck()
        widget = self._ends[i].widget()
        require(type(value) is int and widget.minimum() <= value <= widget.maximum(), "value")
        q = self._db.execute(f"UPDATE OR ABORT main.{table} SET {field}=? WHERE {key}=?", (value, number))
        require(q.rowcount == 1, "conflict")
        self._stale = False

    def values(self):
        """从隔离副本逐项读取，此结果不授予发布权限。"""
        require(self._db is not None, "draft_scope")
        values = []
        for i in range(len(self._ends)):
            table, field, key, number = self._sql(i)
            row = self._db.execute(f"SELECT {field} FROM main.{table} WHERE {key}=?", (number,)).fetchall()
            require(len(row) == 1 and type(row[0][0]) is int, "missing")
            values.append(row[0][0])
        return values

    def cancel(self):
        """撤销本次分支资格，复原副本。再次申请须重新发现，不能复用旧实例。"""
        self._stale = True
        self.reset()

    def reset(self):
        """只撤回本端在副本中的全部临时改动，保留准备时的实际初值。"""
        require(self._db is not None, "draft_scope")
        self._db.execute("ROLLBACK TO preview")


@contextmanager
def _watch(boundary, readable, owner, cells):
    """捕获两个采样点之间恢复原值、换绑再换回、瞬时接管及监听丢失。"""
    guard = {}
    links = []
    touched = False

    def revoke(*_):
        nonlocal touched
        touched = True

    def verify():
        require(not touched and all(links), "interrupted")
        boundary._check(readable, owner, cells, guard)
        require(not touched and all(links), "interrupted")

    try:
        for end in boundary.endpoints:
            w = end.widget()
            guard[w] = {}
            for signature, signal in (("valueChanged(int)", w.valueChanged),
                                      ("rangeChanged(int,int)", w.rangeChanged),
                                      ("sliderPressed()", w.sliderPressed)):
                guard[w][signature] = signal.connect(revoke)
                links.append(guard[w][signature])
            links.append(end.binding.mapper().currentIndexChanged.connect(revoke))
            links.append(w.destroyed.connect(revoke))
        links.append(QApplication.instance().focusChanged.connect(
            lambda old, new: revoke() if old in guard or new in guard else None))
        yield verify
    finally:
        for link in links:
            if link:
                QObject.disconnect(link)


@contextmanager
def detached(boundary, readable, owner, cells):
    """只从获准整库读取的临时文件复制。格授权单独约束分支上允许变动的位置。"""
    boundary.recheck(readable, owner, cells)
    with (_watch(boundary, readable, owner, cells) as recheck,
          closing(sqlite3.connect(":memory:", timeout=0, isolation_level=None)) as db):
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        _bounded_copy(owner, db)
        recheck()
        db.execute("SAVEPOINT preview")
        draft = _Draft(db, boundary.endpoints, recheck)
        try:
            require(draft.values() == [e.value for e in boundary.endpoints], "source_stale")
            yield draft
        finally:
            draft._db = draft._recheck = None
            draft._ends = ()
