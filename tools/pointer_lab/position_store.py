"""临时作品的位置存储实验。两端各持有一条原生 SQLite 连接，准备和拖动不占用事务。"""

from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock


_TMP = Path(__file__).resolve().parents[2] / "build" / "tmp"
_FACTORY = object()
_LATEST = object()


def _point(x, y):
    """仅接受能由 SQLite REAL 无损表示的有限数值，不对整数作静默舍入。"""
    try:
        if all(type(v) in (int, float) and isfinite(v) and float(v) == v for v in (x, y)):
            return float(x), float(y)
    except OverflowError:
        pass
    return None


@dataclass(frozen=True)
class _Change:
    """单一图元的原位置、修订和目标位置。"""

    index: int
    original: tuple
    version: int
    target: tuple


class PositionStore:
    """由 workspace 创建的一路编辑端。只暴露按固定序号进行的位置操作。"""

    def __init__(self, connection, count, *, _factory=None):
        if _factory is not _FACTORY or type(connection) is not sqlite3.Connection:
            raise ValueError("只能通过自建临时作品创建编辑端")
        self._db, self._count = connection, count
        self._lock = Lock()
        self._draft = self._last = None
        self._disabled = False

    def _rows(self):
        """单次读取所有已登记对象。每次取完整结果，不在预览期间保留读游标。"""
        rows = self._db.execute("SELECT id,x,y,version FROM nodes ORDER BY id").fetchall()
        if len(rows) != self._count or any(r[0] != i for i, r in enumerate(rows)):
            raise sqlite3.IntegrityError("作品对象集合异常")
        return rows

    def state(self):
        """在同一个读快照中返回全部位置和版本。"""
        with self._lock:
            if self._disabled:
                raise RuntimeError("编辑端已停止")
            rows = self._rows()
            return tuple(r[1:3] for r in rows), tuple(r[3] for r in rows)

    def snapshot(self):
        """返回已提交的坐标，不含任一端的预览。"""
        return self.state()[0]

    def versions(self):
        """按登记顺序取各对象版本，单独调用不保证和上一次读处于同一时刻。"""
        return self.state()[1]

    def prepare(self, index):
        """按当前已提交的位置和版本建立一次性凭据。准备完成后没有打开的事务。"""
        with self._lock:
            if (self._disabled or self._draft or type(index) is not int or not 0 <= index < self._count):
                return None
            _, x, y, version = self._rows()[index]
            ticket = object()
            self._draft = ticket, _Change(index, (x, y), version, (x, y))
            return ticket

    def preview(self, ticket, x, y):
        """仅替换本端草稿中的绝对目标，绝不向数据库逐帧写入。"""
        with self._lock:
            target = _point(x, y)
            if self._disabled or not self._draft or self._draft[0] is not ticket or target is None:
                return False
            old = self._draft[1]
            self._draft = ticket, _Change(old.index, old.original, old.version, target)
            return True

    def cancel(self, ticket):
        """取消本端尚未提交的预览，不回写旧坐标。"""
        with self._lock:
            if not self._draft or self._draft[0] is not ticket:
                return False
            self._draft = None
            return True

    def _rollback(self, status):
        """显式终止未发布事务。无法确认收尾时停用该端，不重发。"""
        try:
            if self._db.in_transaction:
                self._db.rollback()
            if not self._db.in_transaction:
                return status
        except sqlite3.Error:
            pass
        self._disabled = True
        return "unknown"

    def _apply(self, change):
        """仅在最终提交期间获取写锁。在同一事务内核对每个图元及触发器实际改动次数。"""
        db = self._db
        publishing = False
        try:
            db.execute("BEGIN IMMEDIATE")
            rows = self._rows()
            i, origin, version, target = change.index, change.original, change.version, change.target
            if rows[i] != (i, *origin, version):
                return self._rollback("conflict")
            if origin == target:
                return self._rollback("unchanged")
            baseline = db.total_changes
            updated = db.execute("UPDATE nodes SET x=?,y=?,version=version+1 "
                                 "WHERE id=? AND version=? AND x=? AND y=?",
                                 (*target, i, version, *origin)).rowcount
            rows[i] = (i, *target, version+1)
            if updated != 1 or self._rows() != rows or db.total_changes-baseline != 1:
                return self._rollback("rolled_back")
            publishing = True
            db.commit()
            return "committed"
        except sqlite3.Error as error:
            if publishing and not db.in_transaction:
                self._disabled = True
                return "unknown"
            code = getattr(error, "sqlite_errorcode", -1) & 255
            return self._rollback("busy" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                                  else "rolled_back")
        except BaseException:
            self._disabled = True
            self._rollback("unknown")
            raise

    def commit(self, ticket):
        """每次有效提交尝试都消费票据。仅本端最后一次成功的位置变更可主动撤回。"""
        with self._lock:
            if self._disabled or not self._draft or self._draft[0] is not ticket:
                return "blocked"
            (_, change), self._draft = self._draft, None
            status = self._apply(change)
            if status == "committed":
                self._last = ticket, _Change(change.index, change.target, change.version+1, change.original)
            return status

    def undo_last(self, *, expected=_LATEST):
        """在同一端口锁内匹配原票后提交逆向更新。仅端口所有者主动撤回最新一笔时可省略 expected。"""
        with self._lock:
            if self._disabled or self._draft or self._last is None:
                return "blocked"
            ticket, change = self._last
            if expected is not _LATEST and expected is not ticket:
                return "blocked"
            self._last = None
            return self._apply(change)

    def _close(self):
        """工作区所有者负责停止端口并丢弃未发布预览。"""
        with self._lock:
            self._disabled = True
            self._draft = self._last = None


@contextmanager
def workspace(initial_positions):
    """只在工程 build/tmp 建立独占临时作品。调用者不能指定数据库路径、表或 SQL。"""
    positions = [_point(x, y) for x, y in initial_positions]
    if not positions or any(p is None for p in positions):
        raise ValueError("需要至少一个有限的初始坐标")
    if not _TMP.is_dir() or _TMP.resolve() != _TMP:
        raise RuntimeError("缺少本工作树的 build/tmp")
    with NamedTemporaryFile(dir=_TMP, prefix="qt-position-", suffix=".sqlite3", delete=False) as f:
        path = Path(f.name)
    try:
        with ExitStack() as resources:
            dbs = []
            for _ in range(2):
                db = resources.enter_context(closing(sqlite3.connect(
                    path, timeout=0, isolation_level=None, check_same_thread=False)))
                db.execute("PRAGMA temp_store=MEMORY")
                if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise RuntimeError("无法启用临时作品的 WAL 模式")
                db.execute("PRAGMA synchronous=FULL")
                dbs.append(db)
            dbs[0].execute("CREATE TABLE nodes(id INTEGER PRIMARY KEY, x REAL NOT NULL, y REAL NOT NULL, "
                           "version INTEGER NOT NULL CHECK(version>=0)) STRICT")
            dbs[0].execute("BEGIN IMMEDIATE")
            dbs[0].executemany("INSERT INTO nodes VALUES(?,?,?,0)", ((i, *p) for i, p in enumerate(positions)))
            dbs[0].commit()
            ports = tuple(PositionStore(db, len(positions), _factory=_FACTORY) for db in dbs)
            for port in ports:
                resources.callback(port._close)
            yield ports
    finally:
        if path.parent != _TMP or path.is_symlink():
            raise RuntimeError("临时作品路径异常")
        path.unlink()
