"""对照同一可见离屏窗口内的原生滚动条与独立隐藏滚动条。"""

from contextlib import contextmanager
import json
import os
from time import monotonic

from PySide6.QtCore import QAbstractEventDispatcher, QEvent, QObject, QPoint, Qt, qVersion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QLineEdit, QScrollBar, QStyle, QStyleFactory,
                               QStyleOptionSlider, QWidget)
from shiboken6 import isValid

from .repeat_context import RepeatContext
from .slot_probe import _check, _environment, _host, _image, _primary


_CONTROLS = (QStyle.SC_ScrollBarSubLine, QStyle.SC_ScrollBarAddLine,
             QStyle.SC_ScrollBarSubPage, QStyle.SC_ScrollBarAddPage, QStyle.SC_ScrollBarSlider)
_PHASES = ("down", "move", "move", "up")


def _registered(bar):
    """从当前 GUI 线程实际的事件分发器读取，单位为毫秒。"""
    return {entry.timerId: entry.interval
            for entry in QAbstractEventDispatcher.instance().registeredTimers(bar)}


class _Watch(QObject):
    """只记录真实收件和原生信号。计时器回调不会主动触发动作。"""

    def __init__(self, bar, root=None):
        super().__init__()
        self.bar = bar
        self.root = root
        self.timers, self.actions, self.values, self.children = [], [], [], []
        self.start = monotonic()
        bar.installEventFilter(self)
        bar.actionTriggered.connect(self.actions.append)
        bar.valueChanged.connect(self.values.append)
        if root is not None:
            root.installEventFilter(self)

    def eventFilter(self, obj, event):
        """在定时器交付时核实本控件的真实登记，同时监视宿主控件树。"""
        if obj is self.bar and event.type() == QEvent.Timer:
            ident = event.timerId()
            self.timers.append(dict(atMs=round((monotonic() - self.start) * 1000), id=ident,
                                    intervalMs=_registered(obj).get(ident), before=obj.value(),
                                    actionIndex=len(self.actions)))
        if obj is self.root and event.type() in (QEvent.ChildAdded, QEvent.ChildRemoved, QEvent.LayoutRequest):
            self.children.append(event.type().name)
        return False

    def check(self, start, delta):
        """按实际收件逐个核对动作与数值，不根据休眠时间猜测次数。"""
        _check(self.timers and len(self.actions) == len(self.values)
               and self.values == [start + delta * (i + 1) for i in range(len(self.values))],
               "重复动作和变化序列不一致")
        indices = set()
        for item in self.timers:
            i = item["actionIndex"]
            _check(item["intervalMs"] and i not in indices and i < len(self.actions)
                   and self.actions[i] == self.actions[0] and self.values[i] == item["before"] + delta,
                   "未登记的计时器或计时器没有触发本路动作")
            indices.add(i)
        return dict(timers=self.timers, actions=self.actions, values=self.values)


def _wait(predicate):
    """以事件已经出现为准，超时只用于中断失效测试。"""
    deadline = monotonic() + 3
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    _check(predicate(), "未收到所需的真实计时器事件")


@contextmanager
def _scene(row=0, vertical=False):
    """保持另一控件的键盘焦点。原端和全部对照均使用默认 NoFocus 滚动条。"""
    with _host(QScrollBar, row) as host:
        w = host[0]
        w.setSingleStep(3)
        w.setPageStep(37)
        if vertical:
            w.setOrientation(Qt.Vertical)
            w.resize(53, 233)
            w.setInvertedAppearance(True)
            w.setLayoutDirection(Qt.RightToLeft)
        text = QLineEdit(w.window())
        text.setGeometry(575, 189, 160, 45)
        text.setText("offscreen")
        text.show()
        text.setFocus()
        QApplication.processEvents()
        _check(w.focusPolicy() == Qt.NoFocus and text.hasFocus(), "焦点对照不成立")
        watch = _Watch(w, w.window())
        yield host, text, watch
        _check(not watch.children and text.hasFocus() and text.text() == "offscreen"
               and not QApplication.mouseButtons() and QWidget.mouseGrabber() is None,
               f"焦点、用户文字、原端结构或鼠标状态受影响 {watch.children}")


def _part(w, part):
    """以真实单路控件的样式矩形定位指针。"""
    opt = QStyleOptionSlider()
    w.initStyleOption(opt)
    return w.style().subControlRect(QStyle.CC_ScrollBar, opt, part, w)


def _state(w):
    """含原生按住状态和重复动作的实时读数。"""
    return w.value(), w.isSliderDown(), w.repeatAction().value


def _solo(vertical, part, row):
    """单独经原生窗口走一遍，记录完整状态与公开信号。"""
    with _scene(row, vertical) as ((w, model, delegate, audit), _, _watch):
        rect = _part(w, part)
        axis = QPoint(0, 1) if vertical else QPoint(1, 0)
        start = rect.center()
        sign = 1 if row == 0 else -1
        if part == QStyle.SC_ScrollBarSlider:
            start += axis * (sign * 2)
            mid, end = start + axis * (sign * 17), start + axis * (sign * 28)
        else:
            mid, end = w.rect().center(), start
        path = [p.toTuple() for p in (start, mid, end, end)]
        records = []
        for phase, xy in zip(_PHASES, path, strict=True):
            ns, ne = len(audit.signals), len(audit.events)
            _primary(w, model, delegate, row, phase, xy)
            records.append((_state(w), audit.signals[ns:], audit.events[ne:]))
        return rect, path, records


def _private(ctx, root):
    """检查自有容器从未成为第二张窗口，且不在主窗口子树中。"""
    parent = ctx.editor.parentWidget()
    _check(parent.isWindow() and parent.isHidden() and not ctx.editor.isVisible()
           and parent.windowHandle() is None and ctx.editor.windowHandle() is None
           and QApplication.allWindows() == [root.windowHandle()]
           and ctx.editor not in root.findChildren(QScrollBar), "私有容器进入原端或产生窗口")
    return parent


def _retired(ctx, parent):
    """立即检查原生计时器已注销，再检查延迟销毁确实完成。"""
    _check(ctx.closed and not ctx.held and not _registered(ctx.editor)
           and ctx.post("move", (1, 1)) is None, "残留计时器或迟到事件")
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    _check(not isValid(parent) and not isValid(ctx.editor), "私有部件未释放")


def _pair(vertical, part):
    """交错操作真实窗口与第二路，对照原窗口每一帧的收件、状态、信号和像素。"""
    solo = [_solo(vertical, part, side) for side in (0, 1)]
    with _scene(vertical=vertical) as ((w, model, delegate, audit), _, _watch):
        ctx = RepeatContext(w, 700)
        parent = _private(ctx, w.window())
        _check(ctx.part_rect(part) == solo[1][0] and ctx.hit_test(solo[1][1][0]), "原生部件未匹配")
        ticks, values = [0, 0], []
        for actor in "abababba":
            side = int(actor == "b")
            n = ticks[side]
            ticks[side] += 1
            phase, xy = _PHASES[n], solo[side][1][n]
            expected, signals, events = solo[side][2][n]
            ns, ne = len(audit.signals), len(audit.events)
            if side:
                before = _state(w), _environment(), _image(w)
                value = ctx.post(phase, xy)
                observed = _state(ctx.editor)
                _check(value == observed[0] and before == (_state(w), _environment(), _image(w)),
                       f"原端被改变或第二路被拒绝 {ctx.reason}")
                _private(ctx, w.window())
                values.append(observed)
            else:
                _primary(w, model, delegate, 0, phase, xy)
                observed = _state(w)
            _check(observed == expected and audit.signals[ns:] == ([] if side else signals)
                   and audit.events[ne:] == ([] if side else events),
                   f"原生轨迹不一致 {part} {side} {phase} {observed} {expected}")
        _check(ctx.reason == "released", "没有正常释放")
        _retired(ctx, parent)
        return dict(vertical=vertical, part=part.name, points=solo[1][1],
                    native=[s[0] for s in solo[1][2]], observed=values)


def _hold(cancel):
    """上下两路交错计时。一方移出按键时另一方必须仍有实际收件。"""
    with _scene() as ((w, model, delegate, _audit), text, a):
        original = _part(w, QStyle.SC_ScrollBarAddLine).center().toTuple()
        away = (w.width() // 2, w.height() + 29)
        _primary(w, model, delegate, 0, "down", original)
        ctx = RepeatContext(w, 700)
        parent = _private(ctx, w.window())
        b = _Watch(ctx.editor)
        peer = ctx.part_rect(QStyle.SC_ScrollBarSubLine).center()
        _check(ctx.post("down", peer) == 700 - w.singleStep(), "第二路按下未立即产生一步")
        start = [_registered(bar) for bar in (w, ctx.editor)]
        _check(all(start) and set(start[0]).isdisjoint(start[1]), "计时器未独立登记")
        _wait(lambda: all(any(t["intervalMs"] not in start[i].values() for t in obs.timers)
                          for i, obs in enumerate((a, b))))
        _private(ctx, w.window())
        _check(text.hasFocus() and QWidget.mouseGrabber() is None
               and QApplication.mouseButtons() == Qt.LeftButton, "重复期间原输入环境被改变")
        if cancel:
            _check(ctx.post("move", away) is not None, "第二路不能移出")
            paused, running = b, a
        else:
            _primary(w, model, delegate, 0, "move", away)
            paused, running = a, b
        frozen = len(paused.timers), len(paused.actions), paused.bar.value()
        previous = len(running.timers)
        _check(not _registered(paused.bar), "移出原按钮仍然重复")
        _wait(lambda: len(running.timers) > previous)
        _check(frozen == (len(paused.timers), len(paused.actions), paused.bar.value()), "移出后仍有重复")
        if cancel:
            _check(ctx.post("move", peer) is not None, "第二路不能移回")
        else:
            _primary(w, model, delegate, 0, "move", original)
        _wait(lambda: len(paused.timers) > frozen[0])
        _check(model.index(1, 0).data() == 700, "预览提前写入第二行")
        if cancel:
            ctx.cancel()
            _check(ctx.reason == "cancelled", "取消未生效")
            _retired(ctx, parent)
            previous = len(a.timers)
            _wait(lambda: len(a.timers) > previous)
            _primary(w, model, delegate, 0, "up", original)
        else:
            _primary(w, model, delegate, 0, "up", original)
            previous = len(b.timers)
            _wait(lambda: len(b.timers) > previous)
            _check(ctx.post("up", peer) == b.values[-1] and ctx.reason == "released", "松手未保留实测值")
            _retired(ctx, parent)
            _check(model.setData(model.index(1, 0), ctx.value, Qt.EditRole), "宿主未接纳第二路结果")
        published = [model.index(i, 0).data() for i in range(2)]
        _check(published == [w.value(), 700 if cancel else ctx.value], "最终发布偏离实测或取消误写")
        final = len(a.timers), len(b.timers), w.value(), ctx.value
        _check(not _registered(w), "原端松手后仍留有计时器")
        QTest.qWait(max(a.timers[-1]["intervalMs"], b.timers[-1]["intervalMs"]) + 25)
        _check(final == (len(a.timers), len(b.timers), w.value(), ctx.value), "结束后存在迟到的滚动")
        return dict(cancel=cancel, delayed=start, paused="B" if cancel else "A", frozen=frozen,
                    final=final, published=published, owner=a.check(250, w.singleStep()), peer=b.check(700, -w.singleStep()))


def _stale():
    """改动原生步长不产生 rangeChanged。由下一次真实计时器送达前的校验拦截。"""
    with _scene() as ((w, model, _, _audit), _text, _watch):
        ctx = RepeatContext(w, 700)
        holder = _private(ctx, w.window())
        b = _Watch(ctx.editor)
        press = ctx.part_rect(QStyle.SC_ScrollBarSubLine).center()
        _check(ctx.post("down", press) is not None and _registered(ctx.editor), "未开始自动重复")
        values = list(b.values)
        w.setSingleStep(w.singleStep() + 1)
        _check(not ctx.live, "原端配置已变化")
        _wait(lambda: ctx.closed and not isValid(holder) and not isValid(ctx.editor))
        _check(ctx.reason == "stale" and b.timers and b.timers[-1]["intervalMs"]
               and b.timers[-1]["actionIndex"] == len(b.actions) and b.values == values
               and len(b.actions) == len(values)
               and model.index(1, 0).data() == 700 and ctx.post("up", press) is None,
               "失效后的定时器仍产生新动作")
        return dict(reason=ctx.reason, delivered=b.timers, actions=b.actions, values=b.values)


def main():
    """只在自有离屏进程运行，输出原始计时收件与独立单路对照。"""
    settings = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in settings.items()),
           "需要专用软件离屏进程")
    app = QApplication([])
    _check(app.platformName() == "offscreen", "未启用离屏后端")
    app.setQuitOnLastWindowClosed(False)
    groups = {}
    for style in QStyleFactory.keys():
        _check(app.setStyle(style), "未能选择内置样式")
        groups[style] = [_pair(vertical, part) for vertical in (False, True) for part in _CONTROLS]
    app.setStyle("Fusion")
    holds = [_hold(cancel) for cancel in (True, False)]
    stale = _stale()
    _check(not app.allWindows() and not app.mouseButtons() and not app.topLevelWidgets(),
           "测试窗口、隐藏容器或按键残留")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          styles=groups, holds=holds, stale=stale), allow_nan=False))


if __name__ == "__main__":
    main()
