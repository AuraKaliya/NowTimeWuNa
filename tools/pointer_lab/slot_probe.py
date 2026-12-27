"""同一 QAbstractSlider 实例的两行交错编辑。独立离屏实验，不操作系统指针。"""

from collections import Counter
from contextlib import contextmanager, nullcontext
from itertools import combinations
import json
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSignalBlocker, QThread, Qt, qVersion
from PySide6.QtGui import QImage, QInputDevice, QMouseEvent, QPointingDevice, QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractSlider, QApplication, QDial, QSlider, QStyle, QStyledItemDelegate,
                               QStyleOptionSlider, QWidget)
from shiboken6 import isValid


_START = (250, 700)
_PHASE = ("down", "move", "move", "move", "up")
_EVENT = dict(down=QEvent.MouseButtonPress, move=QEvent.MouseMove, up=QEvent.MouseButtonRelease)


def _check(ok, reason):
    """对照的预期在验证端单独维护。"""
    if not ok:
        raise RuntimeError(reason)


def _state(editor):
    """时间片结束时的真实公开值、手柄位置和按下标志。"""
    return editor.value(), editor.sliderPosition(), editor.isSliderDown()


def _rows(model):
    """两个独立模型单元的真实内容。"""
    return tuple(model.data(model.index(i, 0), Qt.EditRole) for i in (0, 1))


def _mouse(window, device, phase, position):
    """只构建本进程测试事件。窗口坐标来自已授权的离屏控件映射。"""
    p = QPointF(*position)
    scene = window.mapTo(window.window(), p) if isinstance(window, QWidget) else p
    return QMouseEvent(_EVENT[phase], p, scene, window.mapToGlobal(p),
                       Qt.NoButton if phase == "move" else Qt.LeftButton,
                       Qt.NoButton if phase == "up" else Qt.LeftButton, Qt.NoModifier, device)


class _Slot:
    """仅在自建同步分发区借用同一个原生控件。只保存每路公开按住状态和已落下的模型值。"""

    def __init__(self, editor, model, delegate, device, blocked):
        self.editor, self.model, self.delegate = editor, model, delegate
        self.device, self.blocked = device, blocked
        self.held = self.closed = self.busy = False

    def cancel(self):
        """撤销后续调用资格。没有第二份窗口抓取可交还，不向用户伪造松手或回滚模型。"""
        _check(not self.busy, "时间片尚未结束")
        self.held, self.closed = False, True

    def post(self, phase, point):
        """只调原实例的原生处理函数。模型接受原生工具实测值，不计算或回写预期位移。"""
        if self.closed or self.busy:
            return None
        _check((phase == "down") != self.held, "虚拟端手势顺序错误")
        w = self.editor
        app = QApplication.instance()
        _check(app.platformName() == "offscreen" and app.thread() == QThread.currentThread()
               and app.focusWidget() is w and len(app.allWindows()) == 1
               and app.focusWindow() is w.window().windowHandle()
               and type(w) in (QDial, QSlider) and w.hasTracking() and w.isEnabled()
               and w.value() == w.sliderPosition() == _rows(self.model)[0]
               and phase in _EVENT and w.rect().contains(QPoint(*point)), "不是可借用的空闲编辑槽")
        event = _mouse(w, self.device, phase, point)
        calls = dict(down=w.mousePressEvent, move=w.mouseMoveEvent, up=w.mouseReleaseEvent)
        down = w.isSliderDown()
        self.busy = True
        try:
            with QSignalBlocker(w) if self.blocked else nullcontext():
                try:
                    w.setSliderDown(self.held)
                    self.delegate.setEditorData(w, self.model.index(1, 0))
                    calls[phase](event)
                    measured = _state(w)
                    self.held = measured[2]
                finally:
                    w.setSliderDown(down)
                    self.delegate.setEditorData(w, self.model.index(0, 0))
            # 归还原端之后才能发模型变更。此时监听者应当读到原端现场。
            _check(self.model.setData(self.model.index(1, 0), measured[0], Qt.EditRole), "模型没有接纳原生结果")
            if phase == "up":
                self.closed = True
            return measured
        except Exception:
            self.closed = True
            raise
        finally:
            self.busy = False


class _Audit(QObject):
    """采样实际控件收件、公开信号和模型通知时可见的编辑状态，不操作输入。"""

    def __init__(self, editor, neighbor, model):
        super().__init__(editor)
        self.editor = editor
        self.events, self.signals, self.changes = [], [], []
        for widget in (editor, neighbor):
            widget.installEventFilter(self)
        for name in ("valueChanged", "sliderMoved", "sliderPressed", "sliderReleased", "actionTriggered"):
            getattr(editor, name).connect(lambda *values, key=name: self.signals.append((key, *values)))
        model.dataChanged.connect(self.changed)

    def eventFilter(self, obj, event):
        """邻居也在同一离屏窗口内。拖出控件后不能偷换原端事件接收者。"""
        if event.type() in (*_EVENT.values(), QEvent.MouseButtonDblClick):
            self.events.append((obj is self.editor, event.type().name, *event.position().toTuple(),
                                event.pointingDevice() is QPointingDevice.primaryPointingDevice()))
        return False

    def changed(self, first, last, roles):
        """核对模型更新的范围、实际值和通知发生瞬间的可见控件。"""
        self.changes.append((first.row(), last.row(), first.data(Qt.EditRole), _state(self.editor)))


@contextmanager
def _host(kind, current=0):
    """创建一份两行模型、一个标准委托、一个原生控件和相邻的普通部件。"""
    app = QApplication.instance()
    _check(app.platformName() == "offscreen" and not app.allWindows() and app.thread() == QThread.currentThread(),
           "宿主需要独立的离屏主线程")
    root = QWidget()
    root.resize(830, 320)
    w = kind(root)
    w.setRange(0, 1000)
    if kind is QDial:
        w.resize(200, 200)
    else:
        w.setOrientation(Qt.Horizontal)
        w.resize(500, 60)
    w.move(30, 40)
    neighbor = QWidget(root)
    neighbor.setGeometry(30 + w.width() + 2, 40, 235, w.height())
    model = QStandardItemModel(2, 1, root)
    for row, value in enumerate(_START):
        model.setData(model.index(row, 0), value, Qt.EditRole)
    delegate = QStyledItemDelegate(root)
    delegate.setEditorData(w, model.index(current, 0))
    try:
        root.show()
        app.processEvents()
        w.setFocus()
        _check(root.findChildren(QAbstractSlider) == [w] and app.focusWidget() is w
               and app.focusWindow() is root.windowHandle() and not app.mouseButtons(), "离屏交互前提异常")
        yield w, model, delegate, _Audit(w, neighbor, model)
    finally:
        root.close()
        root.deleteLater()
        app.sendPostedEvents(root, QEvent.DeferredDelete)
        _check(not isValid(w) and not app.allWindows(), "离屏窗口没有完成释放")


def _primary(w, model, delegate, row, phase, point):
    """原端始终从原始离屏窗口进入。按放走 QTest 的窗口重载，移动只向窗口分发局部事件。"""
    root = w.window()
    native = root.windowHandle()
    local = w.mapTo(root, QPoint(*point))
    _check(QApplication.platformName() == "offscreen" and root.rect().contains(local), "超出自建窗口")
    if phase == "down":
        QTest.mousePress(native, Qt.LeftButton, Qt.NoModifier, local)
    elif phase == "up":
        QTest.mouseRelease(native, Qt.LeftButton, Qt.NoModifier, local)
    else:
        event = _mouse(native, QPointingDevice.primaryPointingDevice(), phase, local.toTuple())
        QApplication.sendEvent(native, event)
    delegate.setModelData(w, model, model.index(row, 0))
    return _state(w)


def _routes(w, variant):
    """旋钮用两条角度路径。滑块从原生样式返回的手柄矩形取不同按下偏移。"""
    if isinstance(w, QDial):
        if variant:
            return (((30, 115), (24, 55), (235, 80), (109, 26), (109, 26)),
                    ((168, 110), (166, 59), (137, 42), (130, 28), (130, 28)))
        return (((20, 100), (17, 60), (55, 25), (94, 15), (94, 15)),
                ((180, 100), (180, 70), (149, 30), (123, 25), (123, 25)))
    paths = []
    for row in (0, 1):
        option = QStyleOptionSlider()
        w.initStyleOption(option)
        option.sliderValue = option.sliderPosition = _START[row]
        handle = w.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, w)
        start = handle.center().x() + ((-4, 3)[row] if variant else 0)
        offsets = (0, 25, 49, 60, 60) if row == 0 else (0, -21, -33, -51, -51)
        paths.append(tuple((start + dx, 30) for dx in offsets))
    return tuple(paths)


def _solo(kind, variant, row):
    """验收端让每一行单独走真实窗口路径，得到轨迹及公开信号基准。"""
    with _host(kind, row) as (w, model, delegate, audit):
        routes = _routes(w, variant)
        states = []
        for phase, point in zip(_PHASE, routes[row], strict=True):
            n, m = len(audit.signals), len(audit.events)
            value = _primary(w, model, delegate, row, phase, point)
            _check(value[0] == value[1] == _rows(model)[row] and value[2] == (phase != "up"),
                   "单路原生对照不成立")
            states.append((value, audit.signals[n:], audit.events[m:]))
        return routes[row], states


def _environment():
    """原窗口的按键缓存、焦点和显式抓取。实际隐式抓取另由越界收件验证。"""
    app = QApplication.instance()
    return (app.focusWidget(), app.focusWindow(), app.mouseButtons(), app.keyboardModifiers(),
            QWidget.mouseGrabber())


def _image(w):
    """让控件画到内存图像。只比较本次自建控件的渲染结果。"""
    image = QImage(w.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    w.render(image)
    return image


def _trial(kind, baselines, order, device, *, blocked=True, cancel=False, detail=False):
    """同一实例交错处理，两路必须分别等价于单独操作。主端还须保留所有原始可观察事件。"""
    with _host(kind) as (w, model, delegate, audit):
        slot = _Slot(w, model, delegate, device, blocked)
        _check(order.count("a") == 5 and order.count("b") in (range(1, 5) if cancel else (5,)),
               "用例手势长度无效")
        tick = [0, 0]
        expected = [(v, v, False) for v in _START]
        checks = dict.fromkeys(("owner", "peer", "rows", "signals", "events", "paint",
                                "environment", "publish", "route", "late"), True)
        both = outside = resumed = False
        trace = []
        for actor in order:
            side = int(actor == "b")
            n = tick[side]
            before = _rows(model)
            tick[side] += 1
            path, reference = baselines[side]
            point, phase = path[n], _PHASE[n]
            expected[side], signals, events = reference[n]
            ns, ne, nc = len(audit.signals), len(audit.events), len(audit.changes)
            old = _environment()
            crossed = cancelled = False
            if side:
                picture = _image(w)
                state = slot.post(phase, point)
                cancelled = cancel and tick[1] == order.count("b")
                if cancelled:
                    slot.cancel()
                if cancelled or phase == "up":
                    checks["late"] &= (slot.closed and slot.post("move", path[2]) is None
                                       and slot.post("up", path[-1]) is None)
                QApplication.processEvents()
                checks["paint"] &= picture == _image(w)
                checks["environment"] &= old == _environment()
                checks["peer"] &= state == expected[1]
            else:
                crossed = phase == "move" and not w.rect().contains(QPoint(*point))
                if crossed:
                    target = w.window().childAt(w.mapTo(w.window(), QPoint(*point)))
                    _check(type(target) is QWidget and target is not w, "移出路径没有到达邻居")
                state = _primary(w, model, delegate, 0, phase, point)
                if crossed:
                    outside = audit.events[ne:] == [(True, "MouseMove", *point, True)]
                resumed |= slot.closed and phase == "move" and order.index("a") < order.rindex("b")
            both |= slot.held and w.isSliderDown()
            checks["signals"] &= audit.signals[ns:] == ([] if side else signals)
            checks["events"] &= audit.events[ne:] == ([] if side else events)
            checks["owner"] &= _state(w) == expected[0]
            checks["rows"] &= _rows(model) == tuple(x[0] for x in expected)
            changes = audit.changes[nc:]
            notice = [(side, side, state[0], expected[0])] if state[0] != before[side] else []
            checks["publish"] &= changes == notice
            checks["route"] &= (QApplication.focusWidget() is w
                                and QApplication.focusWindow() is w.window().windowHandle()
                                and bool(QApplication.mouseButtons() & Qt.LeftButton) == expected[0][2]
                                and all(is_owner and correct for is_owner, _, _, _, correct in audit.events[ne:]))
            if detail:
                trace.append(dict(side=side, phase=phase, point=point, actual=state, expected=expected[side],
                                  owner=_state(w), rows=_rows(model), signals=audit.signals[ns:],
                                  events=audit.events[ne:], changes=changes,
                                  button=bool(QApplication.mouseButtons()), focused=QApplication.focusWidget() is w,
                                  explicitGrab=QWidget.mouseGrabber() is w,
                                  overNeighbor=crossed, cancelled=cancelled))
        return dict(order=order, checks=checks, trace=trace, logicalOverlap=both, outside=outside,
                    resumed=resumed, finalRows=_rows(model) == tuple(x[0] for x in expected))


def _schedules():
    """两个五帧手势保留内部顺序，排除两种无交叠排列。"""
    for seq in combinations(range(10), 5):
        order = "".join("a" if i in seq else "b" for i in range(10))
        if order not in ("aaaaabbbbb", "bbbbbaaaaa"):
            yield order


def _matrix(kind, variant, device):
    """对照两个独立单路、两种串行、全部交错、提前取消和未阻断信号的情况。"""
    solo = [_solo(kind, variant, row) for row in (0, 1)]
    controls = []
    for order in ("aaaaabbbbb", "bbbbbaaaaa"):
        trial = _trial(kind, solo, order, device)
        _check(all(trial["checks"].values()), "串行基准失效")
        controls.append(order)

    counts = Counter()
    samples = []
    dial = kind is QDial
    for order in _schedules():
        trial = _trial(kind, solo, order, device, detail=order in ("aabbabbbaa", "bbaabaaabb"))
        checks = trial["checks"]
        counts.update(checks)
        counts["orders"] += 1
        counts["all"] += all(checks.values())
        counts["finalRows"] += trial["finalRows"]
        counts["both"] += trial["logicalOverlap"]
        counts["outside"] += trial["outside"]
        counts["resumed"] += trial["resumed"]
        counts["resumedCorrectly"] += trial["resumed"] and checks["owner"] and checks["signals"]
        if trial["trace"]:
            samples.append(trial)
    _check(counts["orders"] == counts["both"] == counts["late"] == counts["route"] == 250 and
           counts["environment"] == counts["events"] == counts["paint"] == 250 and
           counts["outside"] == (250 if dial and variant else 0) and counts["resumed"] == 55,
           f"输入、显示或测试覆盖面发生变化 {counts}")
    _check(counts["all"] == (250 if dial else 0), f"交错实测边界发生变化 {counts}")
    if not dial:
        # 尽管窗口已正确收到松手，滑块仍可能保留错误的按下标志。
        trajectory = next(item["trace"] for item in samples if item["order"] == "aabbabbbaa")
        _check(trajectory[-1]["actual"][2] and not trajectory[-1]["button"] and
               (trajectory[4]["actual"] != trajectory[4]["expected"]) == bool(variant), "手柄偏移反例失效")

    stopped = [_trial(kind, solo, "aa" + "b" * n + "aaa", device, detail=True, cancel=True)
               for n in range(1, 5)]
    for trial in stopped:
        checks = trial["checks"]
        _check(checks["late"] and trial["resumed"] and all(checks.values()) == (dial or not variant),
               "中止后的续拖边界变化")
    leaked = _trial(kind, solo, "aabbabbbaa", device, blocked=False, detail=True)
    _check(not leaked["checks"]["signals"] and ("sliderReleased",) in leaked["trace"][2]["signals"],
           "未屏蔽时的原生信号泄漏未复现")
    return dict(widget=kind.__name__, variant=variant, solo=solo, serial=controls, passed=dict(counts),
                samples=samples, cancellations=stopped, unblocked=leaked)


def main():
    """仅由本地专用进程运行，交错试验只使用一个原生编辑实例。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    _check(QApplication.instance() is None and all(os.environ.get(k) == v for k, v in required.items()),
           "请使用专用软件离屏进程")
    app = QApplication([])
    _check(app.platformName() == "offscreen", "未启用离屏后端")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    device = QPointingDevice("peer", 8374, QInputDevice.Mouse, QPointingDevice.Generic, QInputDevice.Position,
                             1, 3, "peer", parent=app)
    _check(device is not QPointingDevice.primaryPointingDevice(), "两路设备身份重合")
    results = [_matrix(kind, variant, device) for kind in (QDial, QSlider) for variant in (0, 1)]
    _check(not app.allWindows() and not app.mouseButtons(), "存在未回收的离屏窗口或按住状态")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), style=app.style().objectName(),
                          initial=_START, results=results)))


if __name__ == "__main__":
    main()
