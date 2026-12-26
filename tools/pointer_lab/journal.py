"""单写线程的共享文档。历史按来源分开，提交按整组对象发布，不依赖窗口或应用。"""

from dataclasses import dataclass
from threading import get_ident
from types import MappingProxyType


@dataclass(frozen=True, eq=False)
class _Version:
    """以实例标识因果版本。相同内容的外部重建不能冒充旧版本。"""

    value: object


@dataclass(frozen=True, eq=False)
class Edit:
    """每次按下产生全新凭据，引用不可变的原始值。"""

    owner: object
    base: MappingProxyType

    @property
    def original(self):
        """工具只能读取原值，不得到内部版本的写权限。"""
        return {key: row.value for key, row in self.base.items()}


@dataclass(frozen=True)
class _Change:
    """整笔提交的读写集合。用对象版本区分因果撤销和恰好回到相同坐标。"""

    before: dict
    after: dict


class Journal:
    """仅在创建线程上接受不可变业务值。所有写入与重建都必须经过此宿主。"""

    def __init__(self, values, primary, secondary):
        if primary == secondary:
            raise ValueError("输入来源必须不同")
        self._thread = get_ident()
        self.primary, self.secondary = primary, secondary
        self._rows = {k: _Version(v) for k, v in values.items()}
        self._history = {primary: ([], []), secondary: ([], [])}
        self._protected = frozenset()
        self._live = {}

    def _check(self):
        """预览、提交与回退不跨线程，也不在写入中调用宿主回调。"""
        if get_ident() != self._thread:
            raise RuntimeError("须在所属线程访问文档")

    def snapshot(self, *, preview=False):
        """返回一致读视图。只有绘制预览时才叠加未提交的工作。"""
        self._check()
        values = {key: row.value for key, row in self._rows.items()}
        if preview:
            for _, changes in self._live.values():
                values.update(changes)
        return values

    def depth(self, owner):
        """分别统计可见的撤销与重做记录，受阻记录仍保留。"""
        self._check()
        return tuple(map(len, self._history[owner]))

    def active(self, owner):
        """同一路只允许一个正在准备或按住的操作。"""
        self._check()
        live = self._live.get(owner)
        return live[0] if live else None

    def cancel(self, edit):
        """迟到的取消不能释放新手势。"""
        self._check()
        if edit is None or self.active(edit.owner) is not edit:
            return False
        del self._live[edit.owner]
        return True

    def take(self, keys):
        """用户接管任何一个成员，都撤销整笔未提交的虚拟操作。"""
        other = self.active(self.secondary)
        if other and not keys.isdisjoint(other.base):
            self.cancel(other)

    def protect(self, keys):
        """用户选择与临时抓取不同，前者直到用户再次改选前持续有效。"""
        self._check()
        self._protected = frozenset(keys)
        self.take(self._protected)

    def _available(self, owner, keys):
        """用户抢占的时点在完成自身预检之后，失败请求不改变其他手势。"""
        if owner not in self._history or self.active(owner) or not keys or not keys <= self._rows.keys():
            return False
        if owner == self.secondary:
            primary = self.active(self.primary)
            return keys.isdisjoint(self._protected) and (not primary or keys.isdisjoint(primary.base))
        self.take(keys)
        return True

    def begin(self, owner, keys):
        """准备时即绑定整个读写集合和各自的版本。"""
        self._check()
        keys = frozenset(keys)
        if not self._available(owner, keys):
            return None
        edit = Edit(owner, MappingProxyType({k: self._rows[k] for k in keys}))
        self._live[owner] = (edit, edit.original)
        return edit

    def preview(self, edit, values):
        """工具只能给出当前手势的完整结果，未发布中间文档版本。"""
        self._check()
        if self.active(edit.owner) is not edit:
            return False
        state = self._live[edit.owner]
        values = dict(values)
        if self._live.get(edit.owner) is not state:
            return False
        if values.keys() != edit.base.keys():
            self.cancel(edit)
            return False
        self._live[edit.owner] = (edit, values)
        return True

    def _matches(self, rows):
        """在发布点核对每个成员。历史重放不能靠值相等来推测身份。"""
        return all(self._rows.get(k) is version for k, version in rows.items())

    def commit(self, edit):
        """最后一帧才产生一笔历史。空操作保留原有重做分支。"""
        self._check()
        if self.active(edit.owner) is not edit:
            return False
        state = self._live[edit.owner]
        _, values = state
        # 比较可能触发宿主回调。只能发布刚刚检查过且未被替换的那一帧。
        changed = values != edit.original
        if (self._live.get(edit.owner) is not state or not self._matches(edit.base)
                or values.keys() != edit.base.keys()):
            return False
        del self._live[edit.owner]
        if changed:
            before = dict(edit.base)
            after = {key: _Version(value) for key, value in values.items()}
            undo, redo = self._history[edit.owner]
            self._rows = self._rows | after
            undo.append(_Change(before, after))
            redo.clear()
        return True

    def replay(self, owner, *, redo=False, blocked=()):
        """只移动本人的历史游标。后续他人修改或用户当前选区冲突时整笔拒绝。"""
        self._check()
        undo_stack, redo_stack = self._history[owner]
        source, target = (redo_stack, undo_stack) if redo else (undo_stack, redo_stack)
        if not source:
            return False
        change = source[-1]
        current, replacement = (change.before, change.after) if redo else (change.after, change.before)
        if (not current.keys().isdisjoint(blocked) or not self._matches(current)
                or not self._available(owner, current.keys())):
            return False
        self._rows = self._rows | replacement
        target.append(source.pop())
        return True

    def replace(self, values):
        """外部提交或同名重建即产生新身份，保留无关手势。"""
        self._check()
        values = dict(values)
        if not values.keys() <= self._rows.keys():
            raise KeyError("对象不在当前文档中")
        changes = {key: _Version(value) for key, value in values.items()}
        for edit, _ in tuple(self._live.values()):
            if not changes.keys().isdisjoint(edit.base):
                self.cancel(edit)
        self._rows = self._rows | changes
