"""同一 Qt Widgets 窗口内的双端测试。原指针走窗口入口，实验指针走接收端。"""
import json
import os
from contextlib import contextmanager
from itertools import product

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, qVersion
from PySide6.QtGui import QEnterEvent, QInputMethodEvent, QMouseEvent, QPointingDevice
from PySide6.QtWidgets import (
    QApplication, QLineEdit, QScrollBar, QSlider, QStyle, QStyleOptionSlider, QWidget,
)

from .receiver import InputApp, Receiver, Revoked


def _check(ok, message):
    """优化模式下仍须检查。"""
    if not ok:
        raise RuntimeError(message)


class _Witness(QObject):
    """独立记录实际收件控件以及事件内和应用内的输入状态。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.events = []
        self.changes = []

    def eventFilter(self, target, event):
        """不拦截原事件，记录进入控件处理前的离屏数据。"""
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease, QEvent.Wheel):
            self.events.append((target, event.pointingDevice(), event.type(), event.modifiers(),
                                event.buttons(), QApplication.keyboardModifiers(), QApplication.mouseButtons()))
        return False

    def changed(self, value):
        """原生控件已经修改内部值时再次核对焦点和应用缓存。"""
        self.changes.append((value, QApplication.focusWidget(),
                             QApplication.keyboardModifiers(), QApplication.mouseButtons()))


class _Scene:
    """从主题取得原生手柄位置，不假定像素布局。"""

    def __init__(self, app, reverse, offset):
        self.app = app
        self.root = QWidget()
        self.root.resize(652, 328)
        self.editor = QLineEdit(self.root)
        self.editor.setGeometry(50, 245, 485, 34)
        self.items = QSlider(Qt.Horizontal, self.root), QScrollBar(Qt.Horizontal, self.root)
        self.witness = _Witness(self.root)
        for i, widget in enumerate(self.items):
            widget.setGeometry(offset + i * 10, 40 + (1 - i if reverse else i) * 105, 526 - i * 51, 35)
            widget.setRange(0, 500)
            widget.setValue(75 + i * 25)
            widget.installEventFilter(self.witness)
            widget.valueChanged.connect(self.witness.changed)
        self.root.show()
        self.app.processEvents()
        self.editor.setFocus()
        self.router = Receiver(self.root, self.items)

    def start(self, item):
        """命中真实控件的手柄中心，仅用于生成输入。"""
        option = QStyleOptionSlider()
        item.initStyleOption(option)
        pair = ((QStyle.CC_Slider, QStyle.SC_SliderHandle) if isinstance(item, QSlider)
                else (QStyle.CC_ScrollBar, QStyle.SC_ScrollBarSlider))
        handle = item.style().subControlRect(pair[0], option, pair[1], item)
        return item.mapTo(self.root, handle.center())

    def original(self, kind, point, mods=Qt.ShiftModifier):
        """主流仅传窗口坐标，命中、自动捕获和焦点归 Qt 管理。"""
        ev = QMouseEvent(kind, QPointF(point), QPointF(point), QPointF(self.root.mapToGlobal(point)),
                         Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton,
                         Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton,
                         mods, QPointingDevice.primaryPointingDevice())
        self.app.sendEvent(self.root.windowHandle(), ev)

    def read(self):
        """从两个原生对象读取数值、按下状态，不使用接收端的缓存推断效果。"""
        return [(w.value(), w.isSliderDown()) for w in self.items]


@contextmanager
def _scene(app, reverse=False, offset=40):
    """每条轨迹使用独立离屏夹具，防止沿用上一条的捕获。"""
    scene = _Scene(app, reverse, offset)
    try:
        yield scene
    finally:
        scene.root.close()
        scene.root.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


_DOWN, _MOVE, _UP = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease


def _track(app, swap, reverse, first, released, offset, solo=None):
    """原指针和虚拟指针先后按下，同时跨过对方，再反向。释放后另一方继续移动。"""
    with _scene(app, reverse, offset) as s:
        actors = [first, 1 - first]
        order = [(n, _DOWN, 0) for n in actors]
        order.extend((n, _MOVE, dx) for dx in (44, 136, 82) for n in actors[::-1])
        order.extend(((released, _UP, 82), (1 - released, _MOVE, 185), (1 - released, _UP, 185)))
        initial = s.read()
        starts = [s.start(w) for w in s.items]
        capture = None
        tracks = [[], []]
        for role, phase, dx in order:
            if solo is not None and solo != role:
                continue
            i = swap ^ role
            w = s.items[i]
            y = starts[1-i].y() if dx == 136 else starts[i].y()
            point = QPoint(starts[i].x() + dx, y)
            before, previous = s.read(), QApplication.focusWidget()
            s.witness.events.clear()
            s.witness.changes.clear()
            cache = QApplication.keyboardModifiers(), QApplication.mouseButtons()
            if role == 0:
                s.original(phase, point)
            elif phase == _DOWN:
                capture = s.router.press(point, Qt.ControlModifier)
            elif phase == _MOVE:
                s.router.move(capture, point)
            else:
                s.router.release(capture)
            s.app.processEvents()
            after = s.read()
            _check(before[1-i] == after[1-i], "影响了另一侧对象")
            _check(after[i][1] == (phase != _UP), "按下或释放状态有误")
            _check(len(s.witness.events) == 1, "收件次数异常")
            event = s.witness.events[0]
            device = s.router.device if role else QPointingDevice.primaryPointingDevice()
            expected = (w, device, phase, Qt.ControlModifier if role else Qt.ShiftModifier,
                        Qt.NoButton if phase == _UP else Qt.LeftButton)
            _check(event[:5] == expected, "收件对象、设备、修饰键或按键串扰")
            if role:
                _check(QApplication.focusWidget() is previous and event[5:] == cache, "虚拟投递改变原输入")
                _check(all(change[1] is previous and change[2:] == cache for change in s.witness.changes),
                       "控件更新期间覆盖应用输入")
            tracks[role].append(after[i])
        for role, trace in enumerate(tracks):
            if trace:
                _check(not trace[-1][1] and trace[-1][0] != initial[swap ^ role][0], "拖动未生效")
                _check(len({row[0] for row in trace}) >= 3, "没有中间轨迹")
        _check(not s.router.held and not s.router.human and not s.router.unsettled, "指针残留")
        return tracks


def _reject(function, *args):
    """过期事件不得偷偷送达。"""
    try:
        function(*args)
    except Revoked:
        return
    raise RuntimeError("应让出目标或拒绝旧手势")


def _takeover(app, index, original_first):
    """同一目标的优先权。后到者是原指针时，旧释放不能松开用户正在拖动的控件。"""
    with _scene(app) as s:
        w, r = s.items[index], s.router
        if not original_first:
            cap = r.press(s.start(w))
            r.move(cap, s.start(w) + QPoint(40, 0))
        origin = s.start(w)
        s.original(_DOWN, origin)
        _check(w.isSliderDown(), "原流没有收到按下")
        before, count = s.read(), len(s.witness.events)
        _reject(r.press, origin)
        if not original_first:
            _reject(r.move, cap, QPoint(35, 40))
            _reject(r.release, cap)
        _check(len(s.witness.events) == count and s.read() == before, "未获授权的事件到达控件")
        dest = origin + QPoint(100, 0)
        s.original(_MOVE, dest)
        _check(w.isSliderDown() and w.value() > before[index][0], "原流失去捕获")
        s.original(_UP, dest)
        _check(not w.isSliderDown() and not r.held and not r.human, "交还未结束")
        next_cap = r.press(s.start(w))
        if not original_first:
            _reject(r.release, cap)
            _check(w.isSliderDown(), "旧释放穿透下一代手势")
        r.release(next_cap)


def _composition(app):
    """合成预编辑与提交给真实 QLineEdit，检查虚拟滚轮和拖动是否打断组合。"""
    with _scene(app) as s:
        editor, r = s.editor, s.router
        first, second = s.items
        _check(editor.hasFocus(), "编辑器未持有输入")
        editor.setText("甲乙")
        editor.setCursorPosition(1)
        original = editor.grab().toImage()
        s.app.sendEvent(editor, QInputMethodEvent("wuna", []))
        s.app.processEvents()
        before = editor.grab().toImage()
        _check(before != original, "预编辑没有实际显示")
        value = second.value()
        r.scroll(s.start(second), 120)
        _check(second.value() != value, "滚轮没有实际生效")
        start = s.start(first)
        cap = r.press(start, Qt.ControlModifier)
        r.move(cap, start + QPoint(111, 0))
        r.release(cap)
        s.app.processEvents()
        _check(editor.hasFocus() and editor.text() == "甲乙" and editor.cursorPosition() == 1
               and before == editor.grab().toImage(), "预编辑状态改变")
        event = QInputMethodEvent()
        event.setCommitString("乌娜")
        s.app.sendEvent(editor, event)
        _check(editor.hasFocus() and editor.text() == "甲乌娜乙" and editor.cursorPosition() == 3, "提交错误")


def _two_editors(app, virtual_first, virtual_commit_first):
    """单一真实 Qt 焦点。分别投递两套合成预编辑消息，逐帧核对各自的编辑器。"""
    with _scene(app) as s:
        original = s.editor
        secondary = QLineEdit(s.root)
        original.setGeometry(20, 220, 230, 40)
        secondary.setGeometry(320, 220, 230, 40)
        secondary.show()
        controls = (original, secondary)
        for field in controls:
            field.setText("甲乙")
            field.setCursorPosition(1)
        original.setFocus()
        app.processEvents()
        cache = [field.grab().toImage() for field in controls]
        expected = ["甲乙", "甲乙"]
        for pair, commit in ((("shu", "wu"), False), (("shuru", "wuna"), False), (("输入", "乌娜"), True)):
            first = virtual_commit_first if commit else virtual_first
            for n in (first, 1 - first):
                receiver = secondary if n else app.focusObject()
                event = QInputMethodEvent("" if commit else pair[n], [])
                if commit:
                    event.setCommitString(pair[n])
                    expected[n] = "甲" + pair[n] + "乙"
                _check(app.sendEvent(receiver, event) and event.isAccepted(), "未接收到合成输入法事件")
                app.processEvents()
                frames = [field.grab().toImage() for field in controls]
                _check(app.focusObject() is original and original.hasFocus() and not secondary.hasFocus(),
                       "原焦点发生变化")
                _check(frames[n] != cache[n] and frames[1-n] == cache[1-n], "预编辑画面串扰")
                _check([field.text() for field in controls] == expected, "文本交叉或提前提交")
                cache = frames


def _hover(app, first, leave_first):
    """仅核实两个控件的 Qt 进入和离开状态，不把它计为操作系统悬停支持。"""
    with _scene(app) as s:
        devices = (QPointingDevice.primaryPointingDevice(), s.router.device)
        inside = [False, False]
        for incoming, order in ((True, first), (False, leave_first)):
            for index in (order, 1 - order):
                w = s.items[index]
                center = w.rect().center()
                message = (QEnterEvent(center, w.mapTo(s.root, center), w.mapToGlobal(center), devices[index])
                           if incoming else QEvent(QEvent.Leave))
                app.sendEvent(w, message)
                inside[index] = incoming
                _check([item.underMouse() for item in s.items] == inside and s.editor.hasFocus(),
                       "悬停路径串扰")


def _interruption(app, change, index):
    """结构变化后冻结，必须单独核对曾经按下的控件是否仍保持按住。"""
    with _scene(app) as s:
        w = s.items[index]
        p = s.start(w)
        cap = s.router.press(p)
        if change == "hide":
            w.hide()
            w.show()
        elif change == "disable":
            w.setEnabled(False)
            w.setEnabled(True)
        elif change == "move":
            w.move(10, 10)
        else:
            w.setParent(s.editor)
        _reject(s.router.move, cap, p + QPoint(88, 0))
        _check(s.router.unsettled and not s.router.held, "失效目标错误恢复")
        _check(not w.isSliderDown(), f"{change} 后仍按下 {index}")


def _reentry(app):
    """用户松键回调中的下一代手势只能拒绝，回调退出后方可重新申请。"""
    with _scene(app) as s:
        target = s.items[0]
        outcome = []

        def press_again():
            """模拟在原释放调用栈内收到的计划。"""
            try:
                s.router.press(s.start(target))
                outcome.append("sent")
            except Revoked:
                outcome.append("blocked")

        target.sliderReleased.connect(press_again)
        point = s.start(target)
        s.original(_DOWN, point)
        s.original(_UP, point)
        target.sliderReleased.disconnect(press_again)
        _check(outcome == ["blocked"] and not target.isSliderDown(), "释放回调内发生重入")
        s.router.release(s.router.press(point))


def probe():
    """每组并发轨迹与该布局、设备各自单独操作同一控件的全过程比较。"""
    _check(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "必须指定离屏平台")
    _check(QApplication.instance() is None, "须使用独立进程")
    app = InputApp()
    _check(isinstance(app, QApplication) and app.platformName() == "offscreen", "仅限离屏")
    app.setStyle("Fusion")
    app.setCursorFlashTime(0)
    app.setQuitOnLastWindowClosed(False)
    count, sources, preview = 0, 0, None
    for case in product((0, 1), (False, True), (0, 1), (0, 1), (26, 80)):
        pair = _track(app, *case)
        for side in (0, 1):
            alone = _track(app, *case, solo=side)
            _check(alone[side] == pair[side], "并行拖动与单独轨迹不同")
            sources += 1
        count += 1
        if preview is None:
            preview = pair
    for args in product((0, 1), (False, True)):
        _takeover(app, *args)
    _composition(app)
    for first, last in product((0, 1), repeat=2):
        _two_editors(app, first, last)
        _hover(app, first, last)
    for case in product(("hide", "disable", "move", "parent"), (0, 1)):
        _interruption(app, *case)
    _reentry(app)
    return {"qt": qVersion(), "platform": app.platformName(), "dual": count, "solo": sources,
            "takeover": 4, "wheel_and_composition": True, "interruption": 8, "reentry_blocked": True,
            "synthetic_compositions": 4, "local_hover": 4, "sample": preview}


if __name__ == "__main__":
    print(json.dumps(probe(), ensure_ascii=False))
