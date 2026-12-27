"""自建 SQLite 文件上的作品级试验。只使用本实验创建的连接及逐格明确授权。"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import sqlite3
from tempfile import NamedTemporaryFile
from weakref import WeakSet


_TMP = Path(__file__).resolve().parents[2] / "build" / "tmp"
_FACTORY = object()


class Refused(Exception):
    """授权缺失或历史不明，旧票不再可用。"""


def _need(condition, reason):
    """即使禁用断言也强制检查。"""
    if not condition:
        raise Refused(reason)


def _quote(name):
    """只引用原生表元数据给出的名字。"""
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class Patch:
    """定位到同一文件下具备单整数主键的一个值，授权同时限定前后数值。"""

    table: str
    key: int
    field: str
    before: int
    after: int

    @property
    def cell(self):
        """按实际数据源判断重复和接管。"""
        return self.table, self.key, self.field

    def inverse(self):
        """逆向写同样只允许一次精确修改。"""
        return Patch(self.table, self.key, self.field, self.after, self.before)


def _scope(patches):
    """先核实类型再比较，避免 True 和 1 或重复格被集合合并。"""
    _need(type(patches) is tuple and 0 < len(patches) <= 32, "scope")
    for p in patches:
        _need(type(p) is Patch and type(p.table) is str and type(p.field) is str, "scope")
        _need(all(type(v) is int and -(2**63) <= v < 2**63 for v in (p.key, p.before, p.after))
              and p.before != p.after, "value")
    _need(len({p.cell for p in patches}) == len(patches), "duplicate")


@dataclass
class _Image:
    """结构版本与全作品业务值。只在有界小表实验中使用。"""

    version: int
    keys: dict
    values: dict


def _read(db):
    """用元数据枚举所有表，拒绝虚表、生成列和未看完的内容。"""
    tables = db.execute("PRAGMA main.table_list").fetchall()
    _need(1 < len(tables) <= 33, "coverage")
    keys, values = {}, {}
    for _, table, kind, _, without_rowid, _ in tables:
        if table == "sqlite_schema":
            continue
        _need(kind == "table" and not table.lower().startswith("sqlite_"), "schema")
        name = _quote(table)
        columns = db.execute(f"PRAGMA main.table_xinfo({name})").fetchall()
        pk = [i for i, c in enumerate(columns) if c[5]]
        _need(1 < len(columns) <= 32 and len(pk) == 1
              and all(c[2] == "INTEGER" and not c[6] for c in columns), "schema")
        keys[table] = columns[pk[0]][1]
        rows = db.execute(f"SELECT * FROM main.{name} LIMIT 513").fetchall()
        _need(len(rows) <= 512 and len(values) + len(rows)*len(columns) <= 16384, "coverage")
        for row in rows:
            _need(all(type(v) is int for v in row), "schema")
            for col, value in zip(columns, row, strict=True):
                values[table, row[pk[0]], col[1]] = value
    version, = db.execute("PRAGMA main.schema_version").fetchone()
    return _Image(version, keys, values)


def _scalar(db, name):
    """只读查询固定的原生连接状态。"""
    return db.execute("PRAGMA " + name).fetchone()[0]


class _Cursor(sqlite3.Cursor):
    """只持有弱记录，等待用户自己读完、复用或关闭游标。"""

    def _call(self, operation, args):
        """执行期间和未取完的结果都不能放行。异常保留未知状态。"""
        owner = self.connection
        owner.readers.add(self)
        owner.depth += 1
        try:
            result = operation(*args)
            if self.description is None:
                owner.readers.discard(self)
            return result
        finally:
            owner.depth -= 1

    def execute(self, *args):
        """普通 SQL 使用原生实现。"""
        return self._call(super().execute, args)

    def executemany(self, *args):
        """批量执行保留引擎原有行为。"""
        return self._call(super().executemany, args)

    def executescript(self, *args):
        """记录脚本执行期间的忙状态。"""
        return self._call(super().executescript, args)

    def fetchone(self):
        """只承认原生空结果。自定义行工厂可能自己返回 None。"""
        row = super().fetchone()
        if row is None and self.row_factory is None:
            self.connection.readers.discard(self)
        return row

    def fetchmany(self, *args, **kwargs):
        """不为确认末尾而多取用户的一行。"""
        rows = super().fetchmany(*args, **kwargs)
        if not rows:
            self.connection.readers.discard(self)
        return rows

    def fetchall(self):
        """用户主动读到末尾。"""
        rows = super().fetchall()
        self.connection.readers.discard(self)
        return rows

    def __next__(self):
        """遍历正常结束才移除记录。"""
        try:
            return super().__next__()
        except StopIteration:
            if self.row_factory is None:
                self.connection.readers.discard(self)
            raise

    def close(self):
        """按用户请求释放，观察器不代为关闭。"""
        super().close()
        self.connection.readers.discard(self)


class _Primary(sqlite3.Connection):
    """仅自建实验主端明确选用此工厂。不修改现有连接或全局 sqlite3 行为。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.readers = WeakSet()
        self.gap = False
        self.depth = self.selects = self.sequence = 0
        self.last_write = None
        super().set_authorizer(self._observe)

    def _observe(self, action, table, field, schema, origin):
        """仅观察列意图，绝不拒绝用户的 SQL。遗漏时停用本实验的写资格。"""
        if not self.depth and action not in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
            self.gap = True
        if action == sqlite3.SQLITE_SELECT:
            self.selects += 1
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_UPDATE):
            self.sequence += 1
            self.last_write = action, schema, table, field, origin
        return sqlite3.SQLITE_OK

    def set_authorizer(self, *args, **kwargs):
        """用户接管回调后，原观察证据失效，不代为恢复。"""
        self.gap = True
        return super().set_authorizer(*args, **kwargs)

    def witness(self):
        """用无业务数据的只读语句核实观察器仍在，独立于用户的游标。"""
        _need(not self.gap and self.row_factory is None, "observation")
        _need(not self.depth and not self.readers, "reader")
        serial = self.selects
        try:
            self.execute("SELECT 1").fetchall()
        finally:
            if self.selects != serial + 1:
                self.gap = True
        _need(not self.gap, "observation")

    def cursor(self, *args, **kwargs):
        """自选游标工厂仍照常执行，不推断它的读取状态。"""
        if args or kwargs:
            self.gap = True
            return super().cursor(*args, **kwargs)
        return super().cursor(factory=_Cursor)

    def execute(self, *args):
        """连接快捷入口与游标共用状态。"""
        return self.cursor().execute(*args)

    def executemany(self, *args):
        """批量入口使用同一原生游标。"""
        return self.cursor().executemany(*args)

    def executescript(self, *args):
        """脚本入口使用同一原生游标。"""
        return self.cursor().executescript(*args)


class _Work:
    """实验文件由上下文创建。主端连接只作版本见证，事务使用自己的连接。"""

    def __init__(self, path, host, writer, factory):
        _need(factory is _FACTORY, "scope")
        self.path, self.host, self.writer = path, host, writer
        self._opened = host, writer
        self.file_id = path.stat()
        self.live = True

    def _check(self):
        """不为同路径的替代文件、用户活动事务或失效的连接继续工作。"""
        _need(self.live and _same_file(self.path, self.file_id), "identity")
        _need(self.host is self._opened[0] and self.writer is self._opened[1], "connection")
        _need(not self.host.in_transaction, "user_active")
        self.host.witness()
        for db in (self.host, self.writer):
            # 连接私有的 TEMP 触发器不会进入另一个连接的 EXPLAIN，不能绕开宿主规则。
            _need(_scalar(db, "busy_timeout") == 0 and not _scalar(db, "query_only")
                  and _scalar(db, "main.journal_mode") in ("wal", "delete", "persist", "truncate")
                  and _scalar(db, "foreign_keys") and not _scalar(db, "ignore_check_constraints")
                  and not _scalar(db, "trusted_schema"), "storage")
            opened = db.execute("PRAGMA database_list").fetchall()
            _need(len(opened) == 1 and opened[0][1] == "main"
                  and Path(opened[0][2]) == self.path, "namespace")

    def stamp(self):
        """只在同一个连接上纵向比较版本。主端记录编译事件，不修改 SQL。"""
        self._check()
        return (_scalar(self.host, "main.data_version"), self.host.total_changes,
                _scalar(self.writer, "main.data_version"), self.host.sequence)

    def independent(self):
        """另开只读连接，在单个读取事务内核对整个作品。"""
        self._check()
        with closing(_connect(self.path, "ro")) as reader:
            reader.execute("BEGIN")
            return _read(reader)

    def capture(self):
        """记录一致的原件和观察版本，预览期间不持锁。"""
        initial = self.stamp()
        image = self.independent()
        _need(self.stamp() == initial, "overlap")
        return initial, image

    def prepare(self, grant, requested):
        """授权由本地调用者签发。提案只能用授权中同序同值的各格。"""
        _scope(grant)
        _scope(requested)
        _need(requested == grant, "scope")
        stamp, image = self.capture()
        for p in grant:
            _need(image.values.get(p.cell) == p.before and p.field != image.keys[p.table], "stale")
        return Ticket(self, grant, stamp, image, False, _FACTORY)


@dataclass(frozen=True)
class Outcome:
    """实际结果与已进入执行的语句数分开。提交结果不明时不生成撤回票。"""

    state: str
    reason: str
    attempts: int
    effects: tuple
    undo: object = None


def _sql(patch, key):
    """固定更新形状，以主键和原值双重限位，阻止唯一冲突引发替换删除。"""
    table, field = _quote(patch.table), _quote(patch.field)
    return (f"UPDATE OR ABORT main.{table} SET {field}=? WHERE {_quote(key)}=? AND {field}=?",
            (patch.after, patch.key, patch.before))


def _guarded(db, patch, key, compiling, effects):
    """EXPLAIN 只编译。执行时再次安装逐句授权，不能沿用旧的语句缓存。"""
    sql, params = _sql(patch, key)
    writes, denied = [], []

    def authorize(action, table, field, schema, origin):
        """收集实际编译到的写影响。触发器及匿名级联不得借用另一个格子的权限。"""
        edge = (action, schema, table, field, origin)
        effects.append(edge)
        if len(effects) > 256:
            denied.append(edge)
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_UPDATE:
            writes.append(edge)
        allowed = (origin is None and schema == "main" and table == patch.table
                   and ((action == sqlite3.SQLITE_UPDATE and field == patch.field and len(writes) == 1)
                        or (action == sqlite3.SQLITE_READ and field in (patch.field, key))))
        if not allowed:
            denied.append(edge)
            # 仅在 EXPLAIN 下继续收集读写边，以识别有条件触发器和匿名级联。
            if not compiling or action not in (sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_READ,
                                                sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE):
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(authorize)
    try:
        with closing(db.cursor()) as cursor:
            cursor.execute(("EXPLAIN " if compiling else "") + sql, params)
            _need(not denied and len(writes) == 1, "indirect")
            if not compiling:
                _need(cursor.rowcount == 1, "conflict")
    except sqlite3.Error as error:
        if denied:
            raise Refused("indirect") from error
        raise
    finally:
        db.set_authorizer(None)


class Ticket:
    """一笔操作跨任意允许的表。授权、提交结果和一次性逆向授权都绑定本次工作区。"""

    def __init__(self, work, patches, stamp, image, reverse, factory):
        _need(factory is _FACTORY, "scope")
        self._work, self._patches, self._stamp, self._image = work, patches, stamp, image
        self._reverse, self._spent = reverse, False

    def cancel(self):
        """取消旧票不影响用户连接。"""
        self._spent = True

    def _advance(self, stamp, image):
        """只追认一次、一个非目标字段的主端提交。丢通知、多次变化或改回原值均失效。"""
        prior = self._image
        _need(image.version == prior.version and image.keys == prior.keys
              and image.values.keys() == prior.values.keys(), "structure")
        if self._stamp == stamp and prior == image:
            return
        host, count, worker, sequence = self._stamp
        _need(stamp[0] == host and stamp[1] == count+1 and stamp[2] != worker, "history")
        changed = {cell for cell in image.values if image.values[cell] != prior.values[cell]}
        _need(len(changed) == 1 and changed.isdisjoint(p.cell for p in self._patches), "takeover")
        # 一次真实变更必须对应恰好一次直接列更新。不能把同键重建、触发器
        # 或一条语句中对其它列的同值赋回当作已证明无关的编辑。
        table, _, field = next(iter(changed))
        edge = self._work.host.last_write
        _need(edge and edge[0] == sqlite3.SQLITE_UPDATE and edge[4] is None, "row_identity")
        _need(stamp[3] == sequence+1 and edge == (sqlite3.SQLITE_UPDATE, "main", table, field, None), "intent")
        self._stamp, self._image = stamp, image

    def observe(self):
        """收到用户提交通知时读取真实原件。不能解释的变化消耗本票。"""
        _need(not self._spent, "spent")
        try:
            self._advance(*self._work.capture())
        except (OSError, Refused, sqlite3.Error):
            self.cancel()
            raise

    def publish(self):
        """整批先发现，再执行。即使在最后一条发生冲突也只能发布完整结果。"""
        _need(not self._spent, "spent")
        self.cancel()
        work = self._work
        db = work.writer
        began = committing = committed = False
        effects, attempts = [], 0
        try:
            work._check()
            db.execute("BEGIN IMMEDIATE")
            began = True
            stamp = work.stamp()
            self._advance(stamp, _read(db))
            before = self._image
            expected = _Image(before.version, before.keys, before.values.copy())
            count = db.total_changes
            for p in self._patches:
                _guarded(db, p, before.keys[p.table], True, effects)
                expected.values[p.cell] = p.after
            _need(db.total_changes == count and work.stamp() == stamp, "overlap")
            for p in self._patches:
                attempts += 1
                _guarded(db, p, before.keys[p.table], False, [])
                _need(db.total_changes == count+attempts, "unexpected")
            # 原始连接能看到全部新值，另一位读者此时仍只能看到整份旧作品。
            _need(_read(db) == expected and work.independent() == before and work.stamp() == stamp, "unexpected")
            committing = True
            db.execute("COMMIT")
            committed = True
            after, observed = work.capture()
            _need(observed == expected and after[0] != stamp[0] and after[1:] == stamp[1:], "unverified")
            undo = None
            if not self._reverse:
                inverse = tuple(p.inverse() for p in reversed(self._patches))
                undo = Ticket(work, inverse, after, observed, True, _FACTORY)
            return Outcome("verified", "undo" if self._reverse else "publish", attempts, tuple(effects), undo)
        except (OSError, Refused, sqlite3.Error) as error:
            reason = str(error) if isinstance(error, Refused) else getattr(error, "sqlite_errorname", "storage")
            state = "rolled_back" if attempts else "refused"
            if committed or (committing and not db.in_transaction):
                state = "uncertain"
            elif began and db.in_transaction:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    state = "uncertain"
            if state == "uncertain":
                work.live = False
            return Outcome(state, reason, attempts, tuple(effects))
        finally:
            # 出现非数据库异常也不泄漏自有写锁。
            if began and not committed and db.in_transaction:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    work.live = False


def _connect(path, access, factory=sqlite3.Connection):
    """只配置实验私有连接。零等待，禁用预编译复用，已有文件才能打开。"""
    db = sqlite3.connect(path.as_uri()+"?mode="+access, uri=True, isolation_level=None,
                         timeout=0, cached_statements=0, factory=factory)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        return db
    except sqlite3.Error:
        db.close()
        raise


def _same_file(path, identity):
    """只承认自己的文件。清理前同样核实。"""
    return (path.resolve() == path and path.parent == _TMP and not path.is_symlink()
            and path.is_file() and os.path.samestat(path.stat(), identity))


@contextmanager
def synthetic_work():
    """只签发本次临时合成作品，无任意外部路径或现有应用接入入口。"""
    _need(_TMP.is_dir() and _TMP.resolve() == _TMP, "scope")
    with NamedTemporaryFile(dir=_TMP, prefix="work-tx-", suffix=".sqlite3", delete=False) as f:
        path = Path(f.name)
    identity = path.stat()
    try:
        with closing(_connect(path, "rw", _Primary)) as host, closing(_connect(path, "rw")) as writer:
            work = _Work(path, host, writer, _FACTORY)
            try:
                yield work
            finally:
                work.live = False
    finally:
        if _same_file(path, identity):
            for suffix in ("-shm", "-wal", "-journal", ""):
                item = path.with_name(path.name + suffix)
                if item.exists():
                    _need(item.parent == _TMP and item.is_file() and not item.is_symlink()
                          and item.resolve() == item, "cleanup")
                    item.unlink()
