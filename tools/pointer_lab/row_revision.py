"""在自建 Qt 表模型中核实用户每次提交。只追认已落盘、可逐笔解释的非目标格变化。"""

from PySide6.QtCore import Qt

from .cell_store import _identifier, _scalar, require


def _stamp(db):
    """只在同一宿主连接比较：其他连接提交改变版本，本连接写入改变累计行数。"""
    return (_scalar(db, "PRAGMA main.data_version"), _scalar(db, "PRAGMA main.schema_version"),
            _scalar(db, "SELECT total_changes()"))


def _record(source, row, width):
    """核对原模型实际缓存。不依据可见排序、行号或相同的属性值猜测作品主键。"""
    record = source.record(row)
    require(record.count() == width, "source_stale")
    values = tuple(record.value(i) for i in range(width))
    require(all(type(v) is int for v in values), "source_stale")
    return values


class RowRevision:
    """一笔手势的已知行集。所有观察都只读，不在拖动期间持有数据库事务。"""

    def __init__(self, work, source, cell, initial):
        self.work, self.cell = work, cell
        self.version = work.version()
        self.driver = source.database().driver()
        self.stamp = _stamp(source.database())
        self.pk, self.column, fields = work._schema(cell)
        self.width = len(fields)
        self.key = fields[self.pk]
        require(source.primaryKey().fieldName(0) == self.key and source.columnCount() == self.width
                and [source.record().fieldName(i) for i in range(self.width)] == fields, "key")
        rows = work._snapshot(work.db, cell.table, self.key)
        self.rows = {r[self.pk]: r for r in rows}
        require(len(rows) == len(self.rows) and cell.key in self.rows
                and self.rows[cell.key][self.column] == initial, "source_stale")
        self.keys = self._cache(source)
        self._pending = None
        self._announced = False
        self._read = f"SELECT * FROM main.{_identifier(cell.table)} WHERE {_identifier(self.key)}=?"

    def _native(self, db, writes=0):
        """来源、外部提交、结构和连接自己的累计写入必须同时相符。"""
        expected = (*self.stamp[:2], self.stamp[2]+writes)
        require(db.driver() is self.driver and _stamp(db) == expected, "external_change")
        return expected

    def _unchanged(self, source):
        """不能在明知一次用户写入后才查先前的未知变化，重开连接可能重置本地计数。"""
        require(self.work.version() == self.version, "external_change")
        self._native(source.database())

    def about_to_update(self, source, row, record):
        """原生写前通知只作证据，绝不修改用户记录。确认生成字段就是之前编辑的那一个。"""
        require(not self._announced and self._pending is not None and row == self._pending[0],
                "unproven_change")
        _, field, value = self._pending
        require(record.count() == self.width and record.value(field) == value
                and [i for i in range(self.width) if record.isGenerated(i)] == [field], "unproven_change")
        self._unchanged(source)
        self._announced = True

    def observe(self, source, first, last):
        """把编辑中和完成通知配对，只有独立原件证实的单格差异才可更新基线。"""
        row, field = first.row(), first.column()
        require(first.model() is source and last.model() is source and 0 <= row < len(self.keys)
                and last.row() == row, "unproven_change")
        key = self.keys[row]
        if source.isDirty():
            # OnFieldChange 先发出编辑格通知，再在真正落盘后刷新整行。编辑本身不能证明完成。
            require(self._pending is None and first == last and source.isDirty(first)
                    and 0 <= field < self.width and field != self.pk, "unproven_change")
            require(key != self.cell.key or field != self.column, "interrupted")
            self._unchanged(source)
            self._pending = row, field, first.data(Qt.EditRole)
            return
        require(self._announced and self._pending is not None and row == self._pending[0] and field == 0
                and last.column() == self.width-1, "unproven_change")
        _, changed, value = self._pending
        version = self.work.version()
        require(version != self.version, "unproven_change")
        stamp = self._native(source.database(), 1)
        values = _record(source, row, self.width)
        previous = self.rows[key]
        require(type(value) is int and value != previous[changed]
                and values == previous[:changed]+(value,)+previous[changed+1:]
                and self.work.db.execute(self._read, (key,)).fetchall() == [values]
                and self.work.version() == version, "unproven_change")
        self.rows[key], self.version, self.stamp = values, version, stamp
        self._pending = None
        self._announced = False

    def _cache(self, source):
        """每行一次原生 record 读取，按主键对照独立文件，返回当前源模型行序。"""
        require(source.rowCount() == len(self.rows) and source.columnCount() == self.width, "source_stale")
        keys = []
        for i in range(len(self.rows)):
            row = _record(source, i, self.width)
            key = row[self.pk]
            require(row == self.rows.get(key), "source_stale")
            keys.append(key)
        require(len(set(keys)) == len(self.rows), "source_stale")
        self._native(source.database())
        require(self.work.version() == self.version, "external_change")
        return tuple(keys)

    def check(self, source):
        """发布边界核对全部缓存行。中间通知只做一次按主键点读。"""
        require(self._pending is None, "unproven_change")
        require(self._cache(source) == self.keys, "source_stale")

    def locked(self, db, version, before):
        """取得写锁后再次核对所有原件内容和计数，消除检查到写入之间的空隙。"""
        self._native(db)
        require(version == self.version and before == list(self.rows.values()), "external_change")

    def committed(self, db, version, after):
        """只接纳已从另一连接核实过的本笔结果。任何额外变化一律失去独立撤回资格。"""
        stamp = self._native(db, 1)
        self.rows = {r[self.pk]: r for r in after}
        self.stamp, self.version = stamp, version
