"""从两路原生手势到图形内容、导出、渲染、历史回放。只运行专用 Qt Quick 离屏作品。"""

from itertools import combinations, product
import json
import os

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, qVersion
from PySide6.QtGui import QGuiApplication, QPointingDevice, QUndoCommand, QUndoStack
from PySide6.QtQuick import QQuickItem
from shiboken6 import isValid

from .quick_binding import CanvasStartup, QuickCanvas
from .quick_probe import _deliver, _cache
from .vector_fixture import artwork, _require


_PAIRS = tuple(combinations(range(4), 2))
_STEPS = (((0, 0), (24, -16), (41, 11), (29, 32), (29, 32)),
          ((0, 0), (-20, 25), (-37, 18), (-27, -22), (-27, -22)))
_PHASES = ("down", "move", "move", "move", "up")
_STAMP = 1000


def _owner(window, phase, point):
    """主端只向原窗口投事件，不经控制器，也不提供目标引用。"""
    global _STAMP
    _STAMP += 30
    return _deliver(window, QPointingDevice.primaryPointingDevice(), Qt.LeftButton,
                    Qt.NoModifier, phase, point, _STAMP)


def _positions(art):
    """每次读取标量副本，不用会随对象变化的引用。"""
    return [(int(h.x()), int(h.y())) for h in art.handles]


def _center(h):
    """由独立观察者根据控件实时几何生成指针轨迹。"""
    return int(h.x()+h.width()/2), int(h.y()+h.height()/2)


def _plus(a, b):
    """只在测试侧计算期望轨迹。"""
    return a[0]+b[0], a[1]+b[1]


def _active(art):
    """直接读取原生工具，不以调度状态作为抓取依据。"""
    return [next(c for c in h.children() if c.inherits("QQuickDragHandler")).property("active")
            for h in art.handles]


def _stroke(art, layout, order, *, pixels=True, record=False):
    """两个控制点修改同一条路径。最终按实际松手顺序核对每一笔独立的历史。"""
    stack = QUndoStack(art.window)
    initial, original = _positions(art), art.export()
    # 先保留原栈已有的已保存历史，实验不得截断、清空或将其合并。
    prior = QUndoCommand("此前操作")
    stack.push(prior)
    stack.setClean()
    port = QuickCanvas.attach_active()
    flow = port.flow
    expected, frames, ends = initial[:], [], []
    anchors = [_center(art.handles[i]) for i in layout]
    tick = [0, 0]
    both_active = False

    def sample(action, *point):
        """每次位移后从真实路径导出检查。记录中另列出交互原点和栈位置。"""
        QGuiApplication.processEvents()
        d = art.check(expected, pixels=pixels)
        if record:
            frames.append(dict(action=action, point=point, path=d, active=_active(art),
                               step=stack.index()-1, settled=port.settled()))
        return d

    previous = sample("start")
    for label in order:
        side = int(label == "b")
        n = tick[side]
        index, phase = layout[side], _PHASES[n]
        point = _plus(anchors[side], _STEPS[side][n])
        before = _cache()
        if side:
            if phase == "down":
                flow.press(point)
            else:
                flow.advance(flow.ticket, point, release=phase == "up")
            _require(flow.status == ("complete" if phase == "up" else "active") and before == _cache(),
                     f"第二路丢失或改变全局缓存 {order} {n} {flow.status}")
        else:
            _owner(art.window, phase, point)
            if flow.ticket:
                _require(flow.observe(), "非冲突主端移动被误判")
        tick[side] += 1
        if phase == "up":
            ends.append(side)
        expected[index] = _plus(initial[index], _STEPS[side][n])
        current = sample(("peer" if side else "user")+" "+phase, *point)
        active = [False]*len(art.handles)
        for actor, target in enumerate(layout):
            active[target] = 2 <= tick[actor] <= 4
        _require((current != previous) == (phase == "move") and _active(art) == active
                 and port.settled() == (len(ends) == 2)
                 and stack.index() == stack.count() == 1+len(ends) and stack.command(0) is prior,
                 "拖动中没有连续改动真实作品、误动旁项或提前入栈")
        both_active |= sum(active) == 2
        previous = current
    final, saved = expected[:], art.export()
    _require(saved != original and not stack.isClean() and not any(_active(art)), "松手状态或已保存标志不符")
    # 先卸载整个输入接入层，再由原宿主直接回放。已登记的命令要独立存活。
    port.close()
    _require(not isValid(port) and stack.count() == 3, "解绑后栈被破坏")
    for i, actor in enumerate([*ends[::-1], *ends]):
        index = layout[actor]
        expected[index] = initial[index] if i < 2 else final[index]
        if i < 2:
            stack.undo()
        else:
            stack.redo()
        d = art.check(expected, pixels=pixels)
        _require(stack.isClean() == (i == 1) and stack.index() == (2, 1, 2, 3)[i]
                 and stack.command(0) is prior and not any(_active(art)), "撤销跨过原保存点")
        if i in (1, 3):
            _require(art.export() == (original if i == 1 else saved), "整份 SVG 未逐字节还原")
        if record:
            frames.append(dict(action=("undo" if i < 2 else "redo"), point=(), path=d,
                               active=_active(art), step=stack.index()-1, settled=True))
    return dict(nodes=layout, order=order, frames=frames, both_active=both_active)


def _schedules():
    """两个五帧操作保持内部顺序，排除完全串行的两种排列。"""
    for pos in combinations(range(10), 5):
        order = "".join("a" if i in pos else "b" for i in range(10))
        if order not in ("aaaaabbbbb", "bbbbbaaaaa"):
            yield order


def _examples():
    """跨图形、方向和松手顺序输出同一批真实轨迹，不把样例参数暴露给接入层。"""
    examples = []
    for kind, variant, flip, order in product(("curve", "polygon"), (0, 1), (False, True),
                                              ("abababbbaa", "abababaabb")):
        nodes = (2, 1) if flip else (1, 2)
        with artwork(kind, variant) as art:
            examples.append(dict(kind=kind, variant=variant, **_stroke(art, nodes, order, record=True)))
    return examples


def _start(art, index=0, delta=(29, 24)):
    """第二路先完成实际拖动，再由调用者选择继续、停止或制造冲突。"""
    canvas = QuickCanvas.attach_active()
    flow = canvas.flow
    anchor = _center(art.handles[index])
    point = _plus(anchor, delta)
    t = flow.press(anchor)
    _require(t and not flow.advance(object(), point) and flow.ticket is t, "过期事件作用于当前手势")
    t = flow.advance(t, point)
    _require(t and not canvas.settled(), "没有产生持续的原生拖动")
    return canvas, t, point


def _refuse(kind, case):
    """既有按下、空宏或原栈不唯一时，控制器不能开始接收第二路。"""
    with artwork(kind) as art:
        window = art.window
        first = _center(art.handles[0])
        if case != "absent":
            stack = QUndoStack(window)
        if case == "multiple":
            other = QUndoStack(window)
        if case == "macro":
            stack.beginMacro("已有编辑")
        if case == "pressed":
            _owner(window, "down", first)
        if case == "active":
            _owner(window, "down", first)
            _owner(window, "move", _plus(first, (23, 27)))
        try:
            QuickCanvas.attach_active()
        except ValueError:
            pass
        else:
            raise RuntimeError("绑定误入无法证明空闲的窗口")
        if case in ("pressed", "active"):
            end = _plus(first, (33, 24))
            _owner(window, "move", end)
            _owner(window, "up", end)
            _require(_center(art.handles[0]) == end and not any(_active(art)), "拒绝后主端无法继续")
        if case == "macro":
            stack.endMacro()


def _takeover(kind, acquired):
    """用户在本端尚未越过拖动阈值或已实际移动时接管同一个节点。"""
    with artwork(kind) as art:
        win, original = art.window, _positions(art)
        stack = QUndoStack(win)
        canvas = QuickCanvas.attach_active()
        flow = canvas.flow
        point = _center(art.handles[0])
        expected = list(original)
        t = flow.press(point)
        if acquired:
            point = _plus(point, (26, 19))
            expected[0] = _plus(expected[0], (26, 19))
            t = flow.advance(t, point)
        _owner(win, "down", point)
        _require(t and canvas.takeovers == 1 and not canvas.grabbers and not flow.ticket
                 and not flow.advance(t, point) and stack.count() == int(acquired), "主端接管不完整")
        art.check(expected)
        end = _plus(point, (-21, 26))
        _owner(win, "move", end)
        _owner(win, "up", end)
        expected[0] = _plus(expected[0], (-21, 26))
        art.check(expected)
        _require(canvas.settled() and stack.count() == int(acquired)+1, "用户未从接管位置继续")
        stack.undo()
        expected[0] = _plus(expected[0], (21, -26))
        art.check(expected)
        if acquired:
            stack.undo()
        art.check(original)
        canvas.close()


def _cross(kind):
    """先取得独占捕获后交叉移动。重叠时下层节点可能被遮住，只验路径和真实位置。"""
    with artwork(kind) as art:
        w, original = art.window, _positions(art)
        stack = QUndoStack(w)
        c = QuickCanvas.attach_active()
        f = c.flow
        a, b = [_center(item) for item in art.handles[:2]]
        _owner(w, "down", a)
        _require(not f.press(a) and f.status == "conflict", "抢占先到的主端")
        t = f.press(b)
        _owner(w, "move", _plus(a, (22, 16)))
        t = f.advance(t, _plus(b, (23, 17)))
        crossing = (362, 252)
        _owner(w, "move", crossing)
        t = f.advance(t, crossing)
        half = round(art.handles[0].width()/2)
        overlap = [(crossing[0]-half, crossing[1]-half)]*2 + original[2:]
        _require(t and _active(art)[:2] == [True, True], "路径相交导致抓取丢失")
        art.check(overlap, pixels=False)
        _owner(w, "move", b)
        t = f.advance(t, a)
        f.advance(t, a, release=True)
        _owner(w, "up", b)
        art.check([original[1], original[0], *original[2:]])
        _require(c.settled() and stack.count() == 2 and f.status == "complete", "交换位置后未正常提交")
        c.close()


def _burst(kind):
    """两次观察间积累多帧用户位移，另一端停止后主端继续原来抓取。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    with artwork(kind) as art:
        w, start = art.window, _positions(art)
        stack = QUndoStack(w)
        c = QuickCanvas.attach_active()
        f = c.flow
        a, b = [_center(item) for item in art.handles[:2]]
        QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(*a))
        ticket = f.press(b)
        expected = start[:]
        try:
            ticket = f.advance(ticket, _plus(b, (-24, 20)))
            expected[1] = _plus(start[1], (-24, 20))
            for i in range(64):
                delta = (24+(i*3)%23, i%25-12)
                _owner(w, "move", _plus(a, delta))
                expected[0] = _plus(start[0], delta)
                art.check(expected, pixels=i in (0, 31, 63))
            ticket = f.advance(ticket, _plus(b, (-34, 29)))
            expected[1] = _plus(start[1], (-34, 29))
            _require(ticket and c.stop() and not f.advance(ticket, b)
                     and QGuiApplication.mouseButtons() == Qt.LeftButton and stack.count() == 1
                     and _active(art)[0] and not c.settled(), "停止时主端抓取、应用缓存或历史不符")
            _owner(w, "move", _plus(a, (34, 19)))
            expected[0] = _plus(start[0], (34, 19))
            art.check(expected)
        finally:
            QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(*_plus(a, (34, 19))))
        _require(c.settled() and stack.count() == 2 and QGuiApplication.mouseButtons() == Qt.NoButton,
                 "主端释放状态错误")
        stack.undo()
        art.check([start[0], *expected[1:]])
        stack.undo()
        art.check(start)
        c.close()


def _series(kind):
    """同一作品重复双路编辑。多次释放并重建绑定，最后从原栈逐笔核实全部中间版本。"""
    with artwork(kind, 1) as art:
        w, original = art.window, _positions(art)
        stack = QUndoStack(w)
        history = [original]
        c = None
        for run in range(24):
            if run % 6 == 0:
                if c is not None:
                    c.close()
                c = QuickCanvas.attach_active()
            f = c.flow
            ids = (run % 4, (run+1) % 4)
            points = [_center(art.handles[i]) for i in ids]
            start = history[-1]
            expected = start[:]
            t, tick = None, [0, 0]
            order = ("abababaabb", "babababbaa")[run % 2]
            for label in order:
                side = int(label == "b")
                node = ids[side]
                n = tick[side]
                sign = -1 if run % 8 >= 4 else 1
                delta = tuple(sign*v for v in _STEPS[side][n])
                point = _plus(points[side], delta)
                if not side:
                    _owner(w, _PHASES[n], point)
                    if f.ticket:
                        _require(f.observe(), "连续操作的原端观察丢失")
                else:
                    t = f.press(point) if not n else f.advance(t, point, release=n == 4)
                    _require(f.status == ("complete" if n == 4 else "active"), "上一笔状态污染了后续持续拖动")
                expected[node] = _plus(start[node], delta)
                if n == 4:
                    # 另一端仍按住的中间位移不能成为这笔历史的一部分。
                    committed = history[-1][:]
                    committed[node] = expected[node]
                    history.append(committed)
                art.check(expected)
                _require(stack.index() == len(history)-1, "连续编辑提前合并或写入")
                tick[side] += 1
            _require(c.settled() and expected == history[-1], "有未结束的连续手势")
        c.close()
        _require(len(history) == 49 and history[-1] == original and not stack.isClean(), "相同外观不等于原保存点")
        for i in range(47, -1, -1):
            stack.undo()
            art.check(history[i])
            _require(stack.isClean() == (i == 0), "回放时保存点漂移")
        for state in history[1:]:
            stack.redo()
            art.check(state)
        _require(not stack.canRedo() and stack.index() == 48, "连续重做未到末端")


def _branch(kind):
    """独立回放、用户在重做分支上继续编辑、解绑再接入，均不能复活旧票。"""
    with artwork(kind) as art:
        w, start = art.window, _positions(art)
        stack = QUndoStack(w)
        c, t, end = _start(art)
        c.flow.advance(t, end, release=True)
        history, receipt = c.history, c.history.receipt[0]
        for redo in (False, True, False):
            _require(history.replay(receipt, redo=redo) == "verified", "原生栈顶回放失败")
            art.check([_plus(start[0], (29, 24)) if redo else start[0], *start[1:]])
        _require(not c.flow.press(_center(art.handles[1])) and stack.canRedo(), "第二路覆盖用户重做分支")
        pt = _center(art.handles[1])
        after = _plus(pt, (27, 32))
        _owner(w, "down", pt)
        _owner(w, "move", after)
        _owner(w, "up", after)
        art.check([start[0], _plus(start[1], (27, 32)), *start[2:]])
        _require(not stack.canRedo() and stack.count() == 1 and history.replay(receipt, redo=True) == "blocked",
                 "用户分叉后旧记录复活")
        c.close()
        replacement = QuickCanvas.attach_active()
        stack.undo()
        art.check(start)
        _require(replacement.settled() and not replacement.flow.advance(t, end)
                 and replacement.history is history, "旧回调被错误带入新绑定")
        replacement.close()


def _replay_conflict(kind, case):
    """模拟框架联动、同步重入和同一属性改后还原。已生效改动不强制回写。"""
    with artwork(kind) as art:
        stack = QUndoStack(art.window)
        c, t, end = _start(art)
        c.flow.advance(t, end, release=True)
        receipt = c.history.receipt[0]
        subject, other = art.handles[0], art.handles[2]
        seen = []

        def interfere():
            """变更发生在已确认的回放内部，不能只核对最终位置。"""
            if seen:
                return
            seen.append(True)
            node = other if case == "linked" else subject
            x = node.x()
            node.setX(x+2)
            if case == "transient":
                node.setX(x)

        subject.xChanged.connect(interfere)
        result = c.history.replay(receipt)
        QGuiApplication.processEvents()
        before = art.export()
        _require(seen and result == "unknown" and not stack.isClean() and not c.settled()
                 and c.history.replay(receipt, redo=True) == "blocked" and art.export() == before,
                 "提交后的联动被误报成功或盲目重放")
        c.close()


def _prior(kind):
    """一笔已完成命令与后来的冲突独立，用户仍可通过原生栈撤销此前的有效命令。"""
    with artwork(kind) as art:
        stack = QUndoStack(art.window)
        original = _positions(art)
        c, t, end = _start(art)
        c.flow.advance(t, end, release=True)
        pt = _center(art.handles[1])
        t = c.flow.press(pt)
        t = c.flow.advance(t, _plus(pt, (21, 26)))
        _require(t, "原端历史竞争的前置失败")
        stack.push(QUndoCommand("外部变更"))
        c.flow.advance(t, _plus(pt, (41, 29)))
        QGuiApplication.processEvents()
        _require(c.flow.status == "unknown" and not c.grabbers and not any(_active(art))
                 and stack.count() == 2 and not c.settled(), "外部历史被覆盖或仍在捕获")
        stack.undo()
        stack.undo()
        original[1] = _plus(original[1], (21, 26))
        art.check(original)
        _require(not stack.isClean() and stack.index() == 0, "未登记位移被误报为干净或旧命令被连带冻结")
        c.close()


def _lost(kind, mode):
    """在按住期间改变几何、身份、保存点或布局。新帧不得覆盖最新决定。"""
    with artwork(kind) as art:
        stack = QUndoStack(art.window)
        if mode == "save":
            stack.push(QUndoCommand("已有历史"))
        c, t, end = _start(art)
        item = art.handles[0]
        if mode == "user_write":
            item.setX(item.x()+18)
        elif mode == "aba":
            prior = item.x()
            item.setX(prior+16)
            item.setX(prior)
        elif mode == "geometry":
            item.setWidth(item.width()+1)
            item.setWidth(item.width()-1)
        elif mode == "macro":
            stack.beginMacro("宿主正在修改")
        elif mode == "save":
            stack.setClean()
        elif mode == "stack":
            other = QUndoStack(art.window)
        else:
            raise ValueError(mode)
        latest, previous = art.export(), _positions(art)
        c.flow.advance(t, _plus(end, (12, 4)))
        if mode == "macro":
            stack.endMacro()
        QGuiApplication.processEvents()
        _require(c.flow.status == "unknown" and not c.grabbers and not any(_active(art))
                 and art.export() == latest and not c.settled()
                 and not c.flow.advance(t, end) and _positions(art) == previous, "冲突后覆盖了现场")
        c.close()


def _blocked_hit(kind, mode):
    """重叠的两个原生处理器可能同时被动抓取。没有处理器的遮挡层也不能穿透。"""
    with artwork(kind) as art:
        win = art.window
        stack = QUndoStack(win)
        target = art.handles[0]
        anchor = _center(target)
        if mode == "overlap":
            art.handles[1].setPosition(target.position())
        else:
            cover = QQuickItem(win.contentItem())
            cover.setPosition(target.position())
            cover.setSize(target.size())
        c = QuickCanvas.attach_active()
        before = art.export()
        _require(not c.flow.press(anchor) and c.flow.status == "conflict"
                 and not any(c.counts[1]) and stack.count() == 0 and art.export() == before,
                 "歧义按下泄漏给原生工具")
        c.close()


def _startup(kind):
    """同一宿主可在启动前选择启用。既有控件、原有历史栈和作品内容不因接入而改变。"""
    states = []
    for enabled in (False, True):
        boot = CanvasStartup() if enabled else None
        with artwork(kind, 1, with_stack=True) as art:
            win, start = art.window, _positions(art)
            stack, = [c for c in win.children() if type(c) is QUndoStack]
            origin = _center(art.handles[2])
            end = _plus(origin, (25, -27))
            if enabled:
                _require(boot.canvas and boot.canvas.window is win and boot.canvas.history.stack is stack,
                         "未自动接入原有窗口")
                ticket = boot.canvas.flow.press(origin)
                ticket = boot.canvas.flow.advance(ticket, end)
                boot.canvas.flow.advance(ticket, end, release=True)
                _require(boot.canvas.settled(), "自动接入后的工具没有交还")
                boot.close()
            else:
                for phase, point in (("down", origin), ("move", end), ("up", end)):
                    _owner(win, phase, point)
            expected = list(start)
            expected[2] = _plus(expected[2], (25, -27))
            art.check(expected)
            states.append(art.export())
            _require(stack.count() == int(enabled), "原生控制与实验命令归属不清")
            if enabled:
                stack.undo()
                art.check(start)
    _require(states[0] == states[1], "接入前后相同手势产生了不同路径")
    boot = CanvasStartup()
    with artwork(kind):
        _require(boot.attempted and boot.canvas is None, "无授权历史被错误接入")
    with artwork(kind, with_stack=True):
        _require(boot.canvas is None, "初次拒绝后擅自切换到另一作品")
    boot.close()


def _checkpoint(kind, case):
    """保存门槛、完整回读、发生重入及无信号的原生保存反例。"""
    from io import BytesIO
    with artwork(kind) as art:
        stack = QUndoStack(art.window)
        stack.push(QUndoCommand("此前操作"))
        stack.setClean()
        original = art.export()
        c, t, end = _start(art)
        midway = art.export()
        changes, writes = [], []
        stack.cleanChanged.connect(changes.append)
        disk = BytesIO(original)

        def store(data):
            """替代真实文件。直接回读落下的内容，不用写入长度推断成功。"""
            writes.append(1)
            disk.seek(0)
            disk.truncate()
            disk.write(data[:-1] if case == "short" else data)
            if case == "changed":
                stack.undo()
                stack.redo()
            elif case == "error":
                raise OSError("写入结果丢失")
            disk.seek(0)
            return disk.read()

        _require(midway != original and stack.isClean()
                 and c.checkpoint(art.export, store) == "blocked" and not writes,
                 "未落笔的半途版本被保存")
        if case == "bypass":
            store(midway)
            stack.setClean()
            _require(not changes and stack.isClean(), "重新评估 Qt 未通知的原生保存边界")
        last = _plus(end, (21, 20))
        t = c.flow.advance(t, last)
        c.flow.advance(t, last, release=True)
        final = art.export()
        _require(c.settled() and final not in (original, midway), "连续修改没有落下")
        if case == "bypass":
            stack.undo()
            _require(stack.isClean() and art.export() == original != disk.getvalue(),
                     "绕过协议的原生保存反例已变化，需重新评估")
        else:
            status = c.checkpoint(art.export, store)
            _require(len(writes) == 1 and stack.index() == 2 and art.export() == final, "保存时改写作品或盲目重发")
            if case == "ok":
                _require(status == "verified" and stack.isClean() and disk.getvalue() == final, "完整回读失败")
                stack.undo()
                _require(not stack.isClean() and art.export() == original, "错误恢复先前保存点")
                stack.redo()
                _require(stack.isClean() and art.export() == disk.getvalue(), "重做未恢复保存的作品")
            else:
                _require(status == "unknown" and stack.cleanIndex() == -1, "过期回执被错误确认")
        c.close()


def _verify_export(kind):
    """破坏原始绘制、数据或笔刷，验证核验器确实能拒绝只移动手柄的假阳性。"""
    for mode in ("hidden", "path", "brush"):
        with artwork(kind) as art:
            positions = _positions(art)
            art.check(positions)
            if mode == "hidden":
                art.shape.setVisible(False)
            elif mode == "path":
                art.path.setProperty("path", "M 12 14 L 110 150")
            else:
                art.style.setProperty("strokeWidth", 11)
            try:
                art.check(positions)
            except RuntimeError:
                continue
            raise RuntimeError("核验器漏掉了图形、路径或笔刷错误")


def main():
    """每条测试独立建立窗口、文档、工具与历史。只序列化合成数据。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("只允许独立离屏软件进程")
    app = QGuiApplication([])
    result = dict(platform=app.platformName(), qt=qVersion(), examples=_examples())
    total = simultaneous = 0
    for i, order in enumerate(_schedules()):
        with artwork(("curve", "polygon")[i%2], (i//2)%2) as art:
            nodes = _PAIRS[(i//4)%6]
            trace = _stroke(art, nodes if i%3 else nodes[::-1], order)
            simultaneous += trace["both_active"]
            scale = art.window.devicePixelRatio()
            _require(scale == result.setdefault("scale", scale), "同轮离屏缩放改变")
            total += 1
    result["orders"] = total
    result["both_active"] = simultaneous
    result["guards"] = {}
    for kind in ("curve", "polygon"):
        outcomes = []
        for case in ("absent", "multiple", "macro", "pressed", "active"):
            _refuse(kind, case)
            outcomes.append("cold."+case)
        for value in (False, True):
            _takeover(kind, value)
            outcomes.append("takeover."+("captured" if value else "pending"))
        for name, op in (("cross", _cross), ("burst", _burst), ("branch", _branch), ("prior", _prior),
                         ("series", _series),
                         ("startup", _startup), ("export", _verify_export)):
            op(kind)
            outcomes.append(name)
        for case in ("user_write", "aba", "geometry", "macro", "save", "stack"):
            _lost(kind, case)
            outcomes.append("lost."+case)
        for case in ("linked", "transient"):
            _replay_conflict(kind, case)
            outcomes.append("replay."+case)
        for case in ("overlap", "cover"):
            _blocked_hit(kind, case)
            outcomes.append("hit."+case)
        for mode in ("ok", "short", "error", "changed", "bypass"):
            _checkpoint(kind, mode)
            outcomes.append("checkpoint."+mode)
        result["guards"][kind] = outcomes
    _require(not app.allWindows(), "离屏实验有残留窗口")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
