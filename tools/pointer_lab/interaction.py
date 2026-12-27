"""两路离屏原生工具的生命周期。调度只依赖输入端口与能力契约，不识别应用、框架或业务内容。"""

from dataclasses import dataclass
from threading import get_ident
from typing import Protocol


class Port(Protocol):
    """只允许一个界面线程顺序调用自有接收端。"""

    def call(self, command: str) -> dict: ...


@dataclass(frozen=True)
class Plan:
    """当前帧投递到原生工具的位置及需要核验的原生效果。"""

    point: tuple
    expected: object


class Capability(Protocol):
    """一种工具的命中、占用关系和效果核对，独立于框架绑定。"""

    def begin(self, state, point): ...
    def stable(self, old, now, user_event): ...
    def plan(self, state, phase, point) -> Plan | None: ...
    def confirm(self, before, after, phase, expected) -> bool: ...


def _owner(state):
    """绑定、派发、释放都不得改变原端抓取、选区或当前项。"""
    return (state["owner"], state.get("owner_current"), state.get("owner_context"), state["owner_revision"],
            tuple(state["owner_events"]))


def _binding(state):
    """宿主和私有工具均按代次区分，重建同布局不会复用旧凭据。"""
    return state["root"], state["generation"]


def _counts(state, side):
    """真实收件端的单调计数，不以调用成功作为交付依据。"""
    return tuple(state[side + "_events"])


def _tick(before, after, side):
    """连续多帧只在能力端能单独证明期间每个变更的归属时接纳。"""
    diff = tuple(y-x for x, y in zip(_counts(before, side), _counts(after, side), strict=True))
    if len(diff) == 3 and diff[0] == diff[2] == 0 and diff[1] > 1:
        return "burst"
    return {(0, 0, 0): None, (1, 0, 0): "down", (0, 1, 0): "move", (0, 0, 1): "up"}.get(diff, "gap")


def _point(value):
    """只收整型视口坐标。"""
    return (type(value) is tuple and 1 <= len(value) <= 2
            and all(type(x) is int and 0 <= x < 2**31 for x in value))


class Interaction:
    """单个授权宿主的私有原生手势。成功消费一帧才发下一张票，结果不明时冻结。"""

    def __init__(self, port: Port, capability: Capability):
        self.port = port
        self.capability = capability
        self.thread = get_ident()
        self.ticket = self.last = self.binding = None
        self.status = "idle"
        self.busy = self.stop = False

    def _available(self):
        """并发调用不得触碰原生接收端。"""
        return not self.busy and self.thread == get_ident() and self.status != "unknown"

    def _read(self, command="read"):
        """接收端拒绝或回执丢失，交给生命周期清理，不能重发。"""
        result = self.port.call(command)
        if not isinstance(result, dict) or "error" in result:
            raise RuntimeError("原生端未给出有效观察")
        return result

    def _same_host(self, before, after):
        """创建和销毁期间，核对用户状态、共享值及两端事件都未改变。"""
        return (after["clean"] and _owner(before) == _owner(after)
                and _tick(before, after, "peer") is None
                and self.capability.stable(before, after, None))

    def _end(self, status):
        """只清理自己的代次。撤销资格不等于回滚已落入作品的修改。"""
        receipt, self.last, self.ticket = self.last, None, None
        binding, self.binding = self.binding, None
        try:
            if binding is not None:
                current = self._read()
                if binding != _binding(current) or not current["bound"]:
                    status = "unknown"
                else:
                    if status == "complete" and current != receipt:
                        status = "unknown"
                    final = self._read("detach")
                    if (final != self._read() or final["bound"] or _binding(final) != binding
                            or not self._same_host(current, final)):
                        status = "unknown"
        except Exception:
            status = "unknown"
        self.status = status

    def _sync(self):
        """自然输入来自宿主而不经过本调度器。只接受有单帧证据的非冲突用户变化。"""
        current = self._read()
        if not current["bound"] or _binding(current) != self.binding or not current["clean"]:
            return False
        user = _tick(self.last, current, "owner")
        if (user == "gap" or (user is None and _owner(self.last) != _owner(current))
                or _tick(self.last, current, "peer") is not None
                or current["peer"] != self.last["peer"]
                or current.get("peer_revision") != self.last.get("peer_revision")
                or not self.capability.stable(self.last, current, user)):
            return False
        self.last = current
        return True

    def observe(self):
        """可在用户帧结束后更新证据，期间不向任何一端发出输入。"""
        if not self._available() or self.ticket is None:
            return False
        self.busy = True
        try:
            if not self._sync() or self.stop:
                self._end("cancelled" if self.stop else "conflict")
                return False
            return True
        except Exception:
            self._end("unknown")
            return False
        finally:
            self.busy = False

    def press(self, point):
        """先验证目标和占用关系，确认接入不影响用户，再投递第一帧。"""
        if not self._available() or self.ticket is not None or not _point(point):
            return None
        self.stop, self.busy = False, True
        try:
            initial = self._read()
            if (initial["bound"] or not initial["clean"]
                    or not self.capability.begin(initial, point)):
                self.status = "conflict"
                return None
            self.binding = initial["root"], initial["generation"] + 1
            current = self._read("attach")
            if (current != self._read() or not current["bound"] or _binding(current) != self.binding
                    or not self._same_host(initial, current)):
                self._end("unknown")
                return None
            self.last = current
            return self._send("down", point)
        except Exception:
            self._end("unknown")
            return None
        finally:
            self.busy = False

    def advance(self, ticket, point, *, release=False):
        """释放也要复查现场。旧票不影响正在进行的新手势。"""
        if not self._available() or ticket is None or ticket is not self.ticket:
            return None
        self.busy = True
        try:
            if not _point(point) or not self._sync():
                self._end("conflict")
                return None
            return self._send("up" if release else "move", point)
        except Exception:
            self._end("unknown")
            return None
        finally:
            self.busy = False

    def _send(self, phase, point):
        """效果与未受影响的条件都核对通过，才可继续。"""
        plan = self.capability.plan(self.last, phase, point)
        if self.stop or plan is None or not _point(plan.point):
            self._end("cancelled" if self.stop else "conflict")
            return None
        current = self._read("peer " + phase + " " + " ".join(map(str, plan.point)))
        # 原生分发返回后还可能经过同步监听回调。重新向宿主取样，不能直接相信回执。
        if (current != self._read() or not current["clean"] or not current["bound"]
                or _binding(current) != self.binding
                or _owner(current) != _owner(self.last) or _tick(self.last, current, "peer") != phase
                or not self.capability.confirm(self.last, current, phase, plan.expected)):
            self._end("unknown")
        elif self.stop or phase == "up":
            self.last = current
            self._end("cancelled" if self.stop else "complete")
        else:
            self.last = current
            self.ticket = object()
            self.status = "active"
        return self.ticket

    def cancel(self, ticket):
        """仅丢弃本端工具，不补发松手。同步重入时等当前原生调用返回后再销毁。"""
        if ticket is None or ticket is not self.ticket or self.thread != get_ident():
            return False
        self.stop = True
        if not self.busy:
            self.busy = True
            try:
                self._end("cancelled")
            finally:
                self.busy = False
        return True
