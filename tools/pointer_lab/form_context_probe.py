"""没有预登记的标准表单。验收只在独立 Qt 离屏进程加载本文件生成的合成表单。"""

from collections import Counter
from contextlib import contextmanager
import json
import os

from PySide6.QtCore import (QAbstractEventDispatcher, QBuffer, QEvent, QIODevice, QObject, QPoint, Qt,
                            qVersion)
from PySide6.QtGui import QPointingDevice, QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (QAbstractSlider, QApplication, QDataWidgetMapper, QDial, QScrollBar,
                               QSlider, QStyle, QStyleOptionSlider, QWidget)

from .tool_process import ToolProcess
from .form_context import FormGesture, inspect_point
from .native_slot import _check, _mouse, _state
from .slot_probe import _environment, _image, _schedules


_TYPES = (QSlider, QDial, QScrollBar)
_PHASES = ("down", "move", "move", "move", "up")


def _field(kind, x, value):
    """数据与控件名称无关。表单只声明普通 Qt 组件和初始几何。"""
    width, height = (165, 165) if kind is QDial else (368, 42)
    return f'''<widget class="{kind.__name__}" name="tool{x}">
      <property name="geometry"><rect><x>{x}</x><y>41</y><width>{width}</width><height>{height}</height></rect></property>
      <property name="minimum"><number>-200</number></property>
      <property name="maximum"><number>1200</number></property>
      <property name="orientation"><enum>Qt::Horizontal</enum></property>
      <property name="singleStep"><number>7</number></property>
      <property name="pageStep"><number>62</number></property>
      <property name="value"><number>{value}</number></property></widget>'''


@contextmanager
def _form(left, right, swap=False):
    """仅用 Qt 自带加载器创建真实表单。用户与第二路各占一个控件，另一控件作为旁观者。"""
    a, b = (435, 25) if swap else (25, 435)
    content = f"""<ui version="4.0"><class>Window</class>
      <widget class="QWidget" name="root">
      <property name="geometry"><rect><x>0</x><y>0</y><width>838</width><height>308</height></rect></property>
      {_field(left,a,236)}{_field(right,b,829)}
      <widget class="QSlider" name="neutral">
      <property name="geometry"><rect><x>20</x><y>235</y><width>40</width><height>60</height></rect></property>
      </widget></widget></ui>"""
    buffer = QBuffer()
    buffer.setData(content.encode("utf8"))
    _check(buffer.open(QIODevice.ReadOnly), "表单缓冲区")
    loader = QUiLoader()
    loader.clearPluginPaths()
    root = loader.load(buffer)
    buffer.close()
    app = QApplication.instance()
    try:
        root.show()
        app.processEvents()
        owner, target, witness = root.findChildren(QAbstractSlider)
        witness.setFocus()
        _check(type(owner) is left and type(target) is right and (owner.value(), target.value()) == (236, 829)
               and app.focusWidget() is witness, "表单构造异常")
        yield root, owner, target, witness
    finally:
        root.close()
        root.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        _check(not app.allWindows() and not app.mouseButtons() and not app.topLevelWidgets(), "窗口或工具残留")


def _path(w, sign):
    """只用原生公开命中区域构造轨迹。释放点故意偏离最后一次移动。"""
    if type(w) is QDial:
        route = [QPoint(x, y) for x, y in [(45, 120), (25, 79), (57, 30), (111, 34), (140, 63)]]
        if sign < 0:
            route.reverse()
    else:
        opt = QStyleOptionSlider()
        w.initStyleOption(opt)
        cc, part = (QStyle.CC_Slider, QStyle.SC_SliderHandle) if type(w) is QSlider else (
            QStyle.CC_ScrollBar, QStyle.SC_ScrollBarSlider)
        rect = w.style().subControlRect(cc, opt, part, w)
        route = [rect.center()+QPoint(sign*dx, 0) for dx in (2, 26, 45, 69, 54)]
    return [w.mapTo(w.window(), p) for p in route]


def _primary(w, phase, p):
    """原端由窗口鼠标分发，不借用待测代码的私有编辑器。"""
    window = w.window().windowHandle()
    if phase == "down":
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, p)
    elif phase == "up":
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, p)
    else:
        QApplication.sendEvent(window, _mouse(window, QPointingDevice.primaryPointingDevice(), phase, p.toTuple()))
    return _state(w)


def _solo(first, second, swap):
    """单路实际交互的结果、按住状态和通知作为独立基准。"""
    references = []
    for side in (0, 1):
        with _form(first, second, swap) as (_, a, b, witness):
            w = (a, b)[side]
            path = _path(w, (1, -1)[side])
            signals, states = [], []
            w.valueChanged.connect(signals.append)
            start = w.value()
            for k, p in zip(_PHASES, path, strict=True):
                states.append((_primary(w, k, p), tuple(signals)))
            _check(w.value() != start and signals and not w.isSliderDown(), "对照未发生预期手势")
            references.append((path, states))
    return references


def _interleave(proc, first, second, order, swap, ref, cancel=False, record=False):
    """仅由窗内坐标发现工具。合法授权来自夹具持有的准确对象，不会因为发现成功而签发。"""
    with _form(first, second, swap) as (root, a, b, witness):
        seen, trace = [], []
        a.valueChanged.connect(seen.append)
        before = tuple(root.children())
        other = witness.value()
        initial = b.value()
        point = ref[1][0][0]
        candidate = inspect_point(point)
        _check(candidate and candidate.status == "ready", "没有发现既有工具")
        ctx = FormGesture(candidate, authorized=b, process=proc)
        count, active, expected, token = [0, 0], _state(a), initial, None
        for key in order:
            i = int(key == "b")
            n = count[i]
            count[i] += 1
            phase = _PHASES[n]
            p = ref[i][0][n]
            state, signals = ref[i][1][n]
            if not i:
                active = _primary(a, phase, p)
                _check((active, tuple(seen)) == (state, signals), (order, n, active, state))
            else:
                display, environment = _image(a), _environment()
                if phase == "down":
                    token = ctx.begin()
                    _check(token is not None, (order, ctx.status))
                elif phase == "move":
                    _check(ctx.move(token, p), (order, n, ctx.status))
                elif cancel:
                    _check(ctx.cancel(token), "取消失败")
                else:
                    _check(ctx.finish(token, p) == "property_written", (order, ctx.status))
                    expected = state[0]
                _check(ctx.preview == (None if phase == "up" else state[0]) and environment == _environment()
                       and display == _image(a), (order, n, state, ctx.status, ctx.preview))
            _check(_state(a) == active and _state(b) == (expected, expected, False) and witness.value() == other
                   and tuple(root.children()) == before and QApplication.allWindows() == [root.windowHandle()],
                   "源窗口、控件、原端或旁观者异常")
            if record:
                trace.append(dict(side=key, phase=phase, owner=active, preview=ctx.preview, published=b.value()))
        _check(ctx.undo(object()) == "blocked" and ctx.undo(token) == ("blocked" if cancel else "property_written")
               and ctx.undo(token) == "blocked" and ctx.finish(token, p) == "blocked" and _state(a) == active
               and _state(b) == (initial, initial, False), "原端被撤回或票据重复使用")
        ctx.close()
        _check(inspect_point(point).status == "ready", "尚存订阅")
        return trace


def _matrix(proc):
    """按两路各五帧的所有交错比较。交错顺序和空间位置由验收层控制。"""
    rows = []
    for a in _TYPES:
        for b in _TYPES:
            counts, examples = Counter(), []
            reference = [_solo(a, b, swap) for swap in (False, True)]
            for n, order in enumerate(_schedules()):
                # 对同一类原生工具枚举完整时序。混合工具选取分散排列。
                if a is not b and n % 10:
                    continue
                swap = order.startswith("b")
                cancel = (n//10 if a is not b else n)%2 == 1
                detail = not counts["cancel" if cancel else "publish"]
                trace = _interleave(proc, a, b, order, swap, reference[int(swap)], cancel, detail)
                counts["cancel" if cancel else "publish"] += 1
                if detail:
                    examples.append(dict(order=order, cancel=cancel, trace=trace))
            rows.append(dict(owner=a.__name__, peer=b.__name__, counts=dict(counts), examples=examples))
    return rows


def _guards(proc):
    """分开验证发布前拒绝和原件效果。原端按任意时机新增订阅均不能借预演产生改动。"""
    results = {}
    for mode in ("listener", "late", "replaced", "after", "mapper", "source", "size", "blocked", "cover",
                 "property", "restore", "cancel", "missing", "other", "authority", "user", "repeat"):
        with _form(QSlider, QSlider) as (root, a, b, witness):
            start, middle, *_, end = _path(b, -1)
            effects = []

            def changed(value):
                """记录已执行的同步副作用。正向拒绝时一次也不应调用。"""
                effects.append(value)
                witness.setValue(42)

            if mode == "listener":
                b.valueChanged.connect(changed)
            elif mode in ("mapper", "source"):
                model = QStandardItemModel(2, 1, root)
                model.setData(model.index(1, 0), b.value())
                if mode == "mapper":
                    mapper = QDataWidgetMapper(QApplication.instance())
                    mapper.setModel(model)
                    mapper.addMapping(b, 0)
                    mapper.setCurrentIndex(1)
            elif mode == "size":
                b.resize(2501, 50)
            elif mode == "repeat":
                b.setRepeatAction(QAbstractSlider.SliderSingleStepAdd)
            candidate = inspect_point(start)
            if mode in ("listener", "mapper", "source", "repeat", "size"):
                results[mode] = candidate.status
                _check(candidate.status == {"listener": "listener", "mapper": "mapped",
                                            "source": "model", "repeat": "active", "size": "unsupported"}[mode], mode)
                if mode == "mapper":
                    mapper.deleteLater()
                continue
            if mode == "authority":
                for target in (None, a):
                    try:
                        FormGesture(candidate, authorized=target, process=proc)
                    except ValueError:
                        continue
                    raise RuntimeError("发现自动变成了授权")
                results[mode] = "refused"
                continue
            ctx = FormGesture(candidate, authorized=b, process=proc)
            ticket = ctx.begin()
            _check(ticket and ctx.move(ticket, middle), "未进入预演")
            if mode == "late":
                b.valueChanged.connect(changed)
            elif mode == "replaced":
                # 只在一次性合成反例中移除自己的订阅，再按相同数量替换。
                _check(b.valueChanged.disconnect(ctx._links["valueChanged(int)"]), "未能替换接收者")
                b.valueChanged.connect(changed)
            elif mode == "blocked":
                b.blockSignals(True)
            elif mode == "cover":
                obstruction = QWidget(root)
                obstruction.setGeometry(b.geometry())
                obstruction.show()
            elif mode == "property":
                b.setSingleStep(4)
            elif mode == "restore":
                b.setValue(766)
                b.setValue(829)
            elif mode == "cancel":
                _check(ctx.cancel(ticket), "未能取消")
            elif mode == "missing":
                end = None
            elif mode == "other":
                end = _path(a, 1)[1]
            elif mode == "after":
                _check(ctx.finish(ticket, end) == "property_written", "缺少发布前提")
                b.valueChanged.connect(changed)
            elif mode == "user":
                _primary(b, "down", start)
                _primary(b, "move", middle)
                _primary(b, "up", end)
            before = b.value()
            result = ctx.undo(ticket) if mode == "after" else ctx.finish(ticket, end)
            _check(result == "blocked" and ctx.finish(ticket, start) == "blocked"
                   and not effects and b.value() == before and witness.value() == 0, (mode, result, ctx.status))
            if mode == "blocked":
                b.blockSignals(False)
            results[mode] = ctx.status
            ctx.close()
    return results


def _wait(predicate):
    """按真实事件推进，不用固定的重复次数充当成功条件。"""
    from time import monotonic
    deadline = monotonic()+2.5
    while not predicate():
        if monotonic() > deadline:
            raise RuntimeError("原生重复没有按预期推进")
        QTest.qWait(15)


class _Witness(QObject):
    """模拟宿主已有的应用监听。在同一次窗口按下调用栈中争用旧操作。"""

    def __init__(self, root, target):
        super().__init__(root)
        self.root, self.target = root, target
        self.finish = None
        self.observed, self.requests = [], []

    def eventFilter(self, receiver, event):
        """监听其它控件的预演泄漏，不消费任何事件。"""
        if event.type() in (QEvent.MouseButtonPress, QEvent.Timer):
            if isinstance(receiver, QAbstractSlider) and receiver.window() is not self.root:
                self.observed.append(event.type().name)
        if (self.finish and event.type() == QEvent.MouseButtonPress and receiver is self.root.windowHandle()
                and self.root.childAt(event.position().toPoint()) is self.target):
            self.requests.append(self.finish())
        return False


def _takeover(proc, first):
    """窗口层先收件时，目标工具可能还没按住，旧票此时也必须终止。"""
    app = QApplication.instance()
    with _form(QSlider, QSlider) as (root, a, b, _):
        start, mid, *_, end = _path(b, -1)
        watch = _Witness(root, b)
        if first:
            app.installEventFilter(watch)
        ctx = FormGesture(inspect_point(start), authorized=b, process=proc)
        if not first:
            app.installEventFilter(watch)
        try:
            ticket = ctx.begin()
            _check(ticket and ctx.move(ticket, mid), "缺少接管前提")
            watch.finish = lambda: ctx.finish(ticket, end)
            try:
                held = _primary(b, "down", start)
            finally:
                _primary(b, "up", start)
            _check(held == (829, 829, True) and b.value() == 829 and not watch.observed
                   and a.value() == 236 and watch.requests == ["blocked"] and ctx.finish(ticket, end) == "blocked",
                   (first, held, b.value(), watch.requests, watch.observed))
            return dict(first=first, action=watch.requests[0], held=held, leaked=len(watch.observed))
        finally:
            app.removeEventFilter(watch)
            ctx.close()


def _hold(proc):
    """原端持续长按，第二路移出、等待、续按、发布并在原端仍按住时撤回。"""
    with _form(QScrollBar, QScrollBar) as (root, a, b, witness):
        watcher = _Witness(root, b)
        QApplication.instance().installEventFilter(watcher)
        positions = []
        for w in (a, b):
            option = QStyleOptionSlider()
            w.initStyleOption(option)
            part = w.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarAddLine, w)
            positions.append(w.mapTo(root, part.center()))
        p, q = positions
        outside = q+QPoint(0, 43)
        before = b.value()
        ctx = FormGesture(inspect_point(q), authorized=b, process=proc)
        _primary(a, "down", p)
        try:
            token = ctx.begin()
            start = (a.value(), ctx.preview)
            _check(token and start[1] == before+b.singleStep(), "单步按下失败")
            _wait(lambda: a.value() > start[0] and ctx.preview > start[1])
            _check(ctx.move(token, outside), "移出失败")
            frozen = ctx.preview
            progress = a.value()
            _wait(lambda: a.value() >= progress+3*a.singleStep())
            _check(frozen == ctx.preview and b.value() == before, "暂停期间漂移")
            _check(ctx.move(token, q), "移回失败")
            resumed = ctx.preview
            _wait(lambda: ctx.preview > resumed)
            # 主端暂停期间第二路仍须推进。主端移回后再核对真实续按。
            _primary(a, "move", p + QPoint(-100, 0))
            still, before_peer = a.value(), ctx.preview
            _check(before_peer is not None, "主端暂停误撤第二路")
            _wait(lambda: ctx.preview > before_peer)
            _check(a.value() == still, "主端暂停期间被改变")
            _primary(a, "move", p)
            _wait(lambda: a.value() > still)
            _check(ctx.finish(token, q) == "property_written" and b.value() > frozen, "持续按住时未独立发布")
            published = b.value()
            _check(ctx.undo(token) == "property_written" and b.value() == before, "未能只撤回第二路")
            old = a.value()
            _wait(lambda: a.value() > old)
        finally:
            _primary(a, "up", p)
            ctx.close()
        QApplication.instance().removeEventFilter(watcher)
        _check(not watcher.observed, "宿主收到了私有输入")
        last = a.value()
        QTest.qWait(100)
        _check(a.value() == last and b.value() == before and not QApplication.mouseButtons()
               and not QAbstractEventDispatcher.instance().registeredTimers(a)
               and not QAbstractEventDispatcher.instance().registeredTimers(b)
               and witness.value() == 0, "残留输入或延迟写入")
        return dict(first=start, paused=frozen, resumed=resumed, published=published, restored=b.value(),
                    continued=last > old, released=True)


def _dispose(proc):
    """控制器提前销毁时停止本笔自动重复，不依赖调用者再发一次松手。"""
    with _form(QSlider, QScrollBar) as (root, a, b, _):
        p = b.mapTo(root, QPoint(8, b.height()//2))
        ctx = FormGesture(inspect_point(p), authorized=b, process=proc)
        token = ctx.begin()
        _check(token and ctx.preview != b.value(), "缺少已按住的工具")
        ctx.deleteLater()
        QApplication.sendPostedEvents(ctx, QEvent.DeferredDelete)
        _check(proc.advance(token, "sample") is None and ctx.finish(token, p) == "blocked",
               "销毁后仍能驱动私有工具")
        replacement = FormGesture(inspect_point(p), authorized=b, process=proc)
        new = replacement.begin()
        _check(new and replacement.cancel(new) and b.value() == 829 and a.value() == 236, "遗留按住或发布")
        return True


def _loss():
    """预演进程提前退出。旧票应当失效且不在原件重试。"""
    with ToolProcess() as proc, _form(QSlider, QDial) as (_, a, b, _witness):
        p, mid, *_, end = _path(b, -1)
        ctx = FormGesture(inspect_point(p), authorized=b, process=proc)
        ticket = ctx.begin()
        _check(ticket and ctx.move(ticket, mid), "预演未启动")
        proc.close()
        _check(ctx.finish(ticket, end) == "blocked" and ctx.status == "lost" and b.value() == 829 and a.value() == 236,
               "预演退出后触碰了原件")
        return ctx.status


def main():
    """原宿主使用普通 QApplication 和标准 .ui，手势进程独立持有按住、定时器和释放。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in required.items()), "需要离屏环境")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "不允许真实桌面")
    with ToolProcess() as proc:
        matrix, guards, hold = _matrix(proc), _guards(proc), _hold(proc)
        takeover = [_takeover(proc, first) for first in (True, False)]
        disposed = _dispose(proc)
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          matrix=matrix, guards=guards, hold=hold, takeover=takeover,
                          disposed=disposed, loss=_loss()), allow_nan=False))


if __name__ == "__main__":
    main()
