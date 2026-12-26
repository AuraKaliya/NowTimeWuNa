"""普通左键的两路原生移动与宿主共享历史。只运行自建离屏场景。"""
from contextlib import contextmanager
from itertools import product
import json

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, qVersion
from PySide6.QtGui import QPalette, QColor, QImage, QMouseEvent, QPainter, QUndoCommand, QUndoStack
from PySide6.QtWidgets import QApplication, QGraphicsRectItem, QGraphicsItem, QGraphicsScene, QGraphicsView, QGraphicsWidget

from shiboken6 import isValid

from .graphics_probe import _device, _offscreen, _schedule, _TYPES
from .handle_host import HandleHost


def _check(ok, stage):
    """所有检查独立于正式工具状态更新。"""
    if not ok:
        raise RuntimeError(stage)


@contextmanager
def _trial(kind="rect", scale=1, host_type=HandleHost):
    """宿主先创建标准视口、受管图元和文档撤销栈，原生用户选好左侧两项再接入。"""
    scene = QGraphicsScene(0, 0, 460, 290)
    stack = QUndoStack(scene)
    view = QGraphicsView(scene)
    devices = _device(0), _device(1)
    flags = QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsFocusable
    if kind == "widget":
        second = QGraphicsWidget()
        scene.addItem(second)
        second.resize(48, 48)
        second.setAutoFillBackground(True)
        palette = second.palette()
        palette.setColor(QPalette.Window, QColor("blue"))
        second.setPalette(palette)
    else:
        factory = scene.addEllipse if kind == "ellipse" else scene.addRect
        second = factory(0, 0, 48, 48)
    a, b, c, d = items = [scene.addRect(0, 0, 48, 48), second, scene.addEllipse(0, 0, 48, 48),
                           scene.addEllipse(0, 0, 48, 48)]
    for item, pos in zip(items, ((40, 36), (268, 36), (40, 158), (268, 158))):
        item.setFlags(flags)
        item.setPos(*pos)
        if not isinstance(item, QGraphicsWidget):
            item.setBrush(QColor('red' if item in (a, c) else 'blue'))
    root = scene.createItemGroup([b, d]) if kind == "group" else b
    root.setFlags(flags)
    view.resize(640, 430)
    view.scale(scale, scale)
    view.show()
    QApplication.processEvents()

    def event(actor, phase, distance=0, other=False, ctrl=False, source=None):
        """按原始场景坐标构造鼠标输入。只有用户建立多选时显式使用 Ctrl。"""
        point = QPointF(292 if actor else 64, 182 if other else 60)
        point += QPointF(0, distance*16) if actor else QPointF(distance*20, 0)
        pos = view.mapFromScene(point)
        return QMouseEvent(_TYPES[phase][0], pos, view.viewport().mapToGlobal(pos),
                           Qt.NoButton if phase == "move" else Qt.LeftButton,
                           Qt.NoButton if phase == "up" else Qt.LeftButton,
                           Qt.ControlModifier if ctrl else Qt.NoModifier, devices[actor if source is None else source])

    for other in (True, False):
        for phase in ("down", "up"):
            QApplication.sendEvent(view.viewport(), event(0, phase, other=other, ctrl=not other))
    _check(scene.focusItem() is a and set(scene.selectedItems()) == {a, c}, "用户多选失败")
    original = set(scene.items())
    host = host_type(view, stack, root, devices[1])
    _check(set(scene.items()) == original | {host.guard} and not host.guard.isVisible()
           and host.guard.acceptedMouseButtons() == Qt.NoButton, "过滤器改变了画布命中")
    try:
        yield host, items, event
    finally:
        if isValid(host):
            host.close()
        _check(not isValid(host.guard) or host.guard.scene() is None, "过滤器未释放")
        if isValid(view):
            view.close()
            view.setScene(None)
        if isValid(stack):
            stack.clear()
        if isValid(scene):
            scene.clear()


def _positions(items, x, y, group):
    """分别检查两个用户成员和两个候选图元的场景位置。"""
    actual = [i.scenePos().toTuple() for i in items]
    _check(actual == [(40+x, 36), (268, 36+y), (40+x, 158), (268, 158 + (y if group else 0))],
           ("场景几何不符", actual, x, y))


def _frame(scene, x, y, group):
    """由已知输入推导采样位置。位移后的新增与露出区域均须符合画面。"""
    image = QImage(460, 290, QImage.Format_RGB32)
    image.fill(Qt.white)
    with QPainter(image) as painter:
        scene.render(painter)
    for top in (36, 158):
        dy = y if group or top == 36 else 0
        _check(image.pixelColor(78+x, top+24) == QColor("red")
               and image.pixelColor(292, top+38+dy) == QColor("blue"), "移动目标没有渲染")
        if dy:
            _check(image.pixelColor(292, top+10) == QColor("white"), "目标原处仍有残影")
        if x:
            _check(image.pixelColor(50, top+24) == QColor("white"), "用户原处仍有残影")


def _dual(kind, scale, first, release, host_type=HandleHost, settle=None):
    """原生主端经过视口，第二路只通过空白句柄计算位移，结束时才发布。"""
    with _trial(kind, scale, host_type) as (h, items, event):
        scene, stack = h.scene, h.stack
        if settle:
            for _ in range(3):
                QApplication.processEvents()
        a, b, c, d = items
        x = y = preview = seq = 0
        held = [False, False]
        both = False
        changed = []
        focus = QApplication.focusWidget()
        scene.selectionChanged.connect(lambda: changed.append("selected"))
        scene.focusItemChanged.connect(lambda: changed.append("focus"))
        for actor, phase, step in _schedule(first, release):
            mouse = event(actor, phase, step)
            held[actor] = phase != "up"
            if actor:
                if phase == "down":
                    token = h.prepare(mouse)
                    _check(token is not None, "未准备句柄")
                _check(h.submit(token, seq, mouse), ("句柄分派失败", phase, step))
                seq += 1
                preview = step*16
                if phase == "up":
                    if settle:
                        _check(h.release.state == "waiting" and stack.index() == 0, "仅受理时写入了作品")
                        _positions(items, x, 0, kind == "group")
                        settle(h)
                        _check(h.release.state == "committed", ("等待后未发布", h.release.state))
                    y = preview
            else:
                QApplication.sendEvent(h.view.viewport(), mouse)
                x = step*20
            QApplication.processEvents()
            _positions(items, x, y, kind == "group")
            _frame(scene, x, y, kind == "group")
            _check(stack.index() == stack.count() == int(bool(y)), "提交边界异常")
            _check(scene.mouseGrabberItem() is (a if held[0] else None) and bool(h.drag) == held[1], "原生抓取异常")
            if held[1]:
                native = h.drag
                _check(not native.scene.views() and native.scene.items() == [native.handle]
                       and native.scene.mouseGrabberItem() is native.handle
                       and native.handle.pos() - native.origin == QPointF(0, preview), "代理图元不符")
                both |= held[0] and bool(x and preview)
            _check(not changed and set(scene.selectedItems()) == {a, c} and scene.focusItem() is a
                   and QApplication.focusWidget() is focus, "用户选区或焦点被改写")
        _check(both, "缺少双路移动")
        for redo in (False, True):
            key = h.prepare_replay(token, redo=redo) if settle else token
            _check(key and h.replay(key, redo=redo), "未能申请撤销或重做")
            if settle:
                settle(h)
                _check(h.release.state == "committed", "原栈回放未生效")
            _positions(items, x, y if redo else 0, kind == "group")
        _positions(items, x, y, kind == "group")
        stack.undo()
        _positions(items, x, 0, kind == "group")
        _frame(scene, x, 0, kind == "group")
        _check(not h.replay(token, redo=True) and stack.canRedo(), "原生撤销后旧凭据复活")
        stack.redo()
        _positions(items, x, y, kind == "group")
        _frame(scene, x, y, kind == "group")
        _check(not changed and scene.mouseGrabberItem() is None, "释放后改变原用户状态")


def _conflict(case):
    """用现有组验证按下、移动和历史回退各阶段都尊重原生占用。"""
    with _trial("group") as (h, items, event):
        a, b, c, d = items
        stack = h.stack
        down = event(1, "down")
        token = h.prepare(down)
        _check(token, "前置命中失败")

        def take():
            """来自主端设备的真实视口点击，落在组内另一个成员。"""
            for phase in ("down", "up"):
                QApplication.sendEvent(h.view.viewport(), event(1, phase, other=True, source=0))
                if phase == "down":
                    _check(h.scene.mouseGrabberItem() in (h.root, d), "用户没有抓取组成员")

        if case in ("cross_root", "foreign_stack"):
            target = (b, d) if case == "cross_root" else h.root
            stack = stack if case == "cross_root" else QUndoStack()
            try:
                HandleHost(h.view, stack, target, h.device)
            except ValueError:
                return
            raise RuntimeError("跨根或跨文档绑定")
        if case == "queued":
            take()
            _check(not h.submit(token, 0, down), "旧按下获准")
            return
        _check(h.submit(token, 0, down), "按下失败")
        if case == "reentry":
            class Interrupt(QObject):
                """在原生工具实际接收移动的同步回调中接管。"""
                def eventFilter(self, target, ev):
                    if ev.type() == QEvent.GraphicsSceneMouseMove:
                        take()
                    return False

            nested = Interrupt()
            h.drag.scene.installEventFilter(nested)
            _check(not h.submit(token, 1, event(1, "move", 1)) and not h.drag
                   and h.root.isSelected(), "回调内未能接管")
        else:
            _check(h.submit(token, 1, event(1, "move", 1)), "移动失败")
        up = event(1, "up", 1)
        if case == "cancel":
            _check(h.cancel(token), "取消失败")
            next_token = h.prepare(down)
            _check(next_token and not h.cancel(token), "旧取消影响新抓取")
        elif case == "last_check":
            class Abort(QGraphicsRectItem):
                """最后一次绑定复查也可能触发用户取消。"""
                calls = 0
                revoked = False

                def sceneEventFilter(self, watched, signal):
                    """等待释放事件处理完成，在发布前取消。"""
                    if signal is h.guard.ping:
                        self.calls += 1
                        if self.calls == 2:
                            self.revoked = h.cancel(token)
                    return False

            abort = Abort()
            h.scene.addItem(abort)
            h.root.installSceneEventFilter(abort)
            accepted = h.submit(token, 2, up)
            h.root.removeSceneEventFilter(abort)
            h.scene.removeItem(abort)
            _check(abort.revoked and not accepted and stack.index() == 0, "复查中取消仍被发布")
            _positions(items, 0, 0, True)
            return
        elif case == "temporary_grab":
            h.root.grabMouse()
            h.root.ungrabMouse()
        elif case == "reattach":
            h.scene.removeItem(h.root)
            h.scene.addItem(h.root)
        elif case == "hidden":
            h.view.hide()
            h.view.show()
        elif case == "selection":
            h.root.setSelected(True)
            h.root.setSelected(False)
        elif case == "overlay":
            overlay = h.scene.addRect(268, 158, 48, 48)
            overlay.setAcceptedMouseButtons(Qt.NoButton)
            overlay.setZValue(50)
            _check(h.view.itemAt(h.view.mapFromScene(QPointF(292, 182))) is overlay, "缺少覆盖物")
            take()
        elif case == "camera":
            h.view.scale(1.1, 1.1)
        elif case == "stack":
            stack.setUndoLimit(1)
            stack.push(QUndoCommand("用户编辑"))
            _check(not h.prepare(down), "挤掉用户撤销栈的旧命令")
        elif case == "geometry":
            d.moveBy(7, 0)
        elif case == "wrong_device":
            up = event(1, "up", 1, source=0)
        elif case in ("redo", "later_command", "later_geometry", "grab"):
            _check(h.submit(token, 2, up), "前置提交失败")
            if case == "redo":
                stack.undo()
                _check(stack.canRedo() and not h.prepare(down), "覆盖用户重做分支")
                stack.redo()
            elif case == "later_command":
                stack.push(QUndoCommand("用户编辑"))
                _check(not h.replay(token) and stack.index() == 2, "跨越用户命令")
            elif case == "grab":
                h.root.grabMouse()
                _check(not h.replay(token) and stack.index() == 1, "用户抓取中撤销")
                h.root.ungrabMouse()
            else:
                h.root.moveBy(7, 0)
                _check(not h.replay(token) and stack.index() == 1, "覆盖用户修改")
                stack.undo()
                _check(b.scenePos() == QPointF(275, 52) and d.scenePos() == QPointF(275, 174),
                       "宿主直接撤销覆盖用户修改")
                return
            _positions(items, 0, 16, True)
            return
        _check(not h.submit(token, 2, up) and stack.index() == int(case == "stack"), "拒绝后残留写入")
        _check(b.scenePos() == QPointF(268, 36)
               and d.scenePos() == QPointF(275 if case == "geometry" else 268, 158), "撤销误写")


def _aba(kind):
    """恢复到同值时快照无法区分前史。对照有无宿主变更通知的行为。"""
    results = {}
    for reported in (False, True):
        with _trial() as (h, items, event):
            start = event(1, "down")
            token = h.prepare(start)
            _check(h.submit(token, 0, start) and h.submit(token, 1, event(1, "move", 1)), "缺少工作预览")
            if kind == "move":
                h.root.moveBy(9, 0)
            else:
                h.root.setParentItem(items[2])
            _check(h.root.scenePos() != QPointF(268, 36), "没有发生实际外部变更")
            if reported:
                h.invalidate()
            if kind == "move":
                h.root.moveBy(-9, 0)
            else:
                h.root.setParentItem(None)
            _check(h.root.scenePos() == QPointF(268, 36), "外部变更未恢复")
            accepted = h.submit(token, 2, event(1, "up", 1))
            _check(accepted != reported and h.stack.index() == int(accepted), "同值反例发生变化，须重新评估")
            _positions(items, 0, 16 if accepted else 0, False)
            if reported:
                results["reported_blocked"] = not accepted
            else:
                results["unreported_accepted"] = accepted
    with _trial("widget") as (h, items, event):
        start = event(1, "down")
        token = h.prepare(start)
        _check(h.submit(token, 0, start) and h.submit(token, 1, event(1, "move", 1)), "标准图形控件未抓取")
        if kind == "move":
            h.root.moveBy(9, 0)
            h.root.moveBy(-9, 0)
        else:
            h.root.setParentItem(items[2])
            h.root.setParentItem(None)
        _check(h.epoch.serial > 0 and h.drag is None and not h.submit(token, 2, event(1, "up", 1))
               and h.stack.index() == 0, "框架信号未撤销旧手势")
        _positions(items, 0, 0, False)
        results["signal_blocked"] = True
    return results


def probe():
    """两个路径顺序、两个视口倍率及三种授权根分别计数。"""
    app = _offscreen()
    app.setQuitOnLastWindowClosed(False)
    cases = {}
    for kind in ("rect", "ellipse", "group", "widget"):
        cases[kind] = 0
        for scale, first, release in product((1, 1.25), (0, 1), (0, 1)):
            _dual(kind, scale, first, release)
            cases[kind] += 1
    guards = ("cross_root", "foreign_stack", "queued", "reentry", "cancel", "selection", "overlay",
              "camera", "stack", "geometry", "wrong_device", "redo", "later_command", "later_geometry", "grab",
              "temporary_grab", "reattach", "hidden", "last_check")
    for case in guards:
        try:
            _conflict(case)
        except Exception as exc:
            raise RuntimeError(case) from exc
    return dict(platform=app.platformName(), qt=qVersion(), scale=app.devicePixelRatio(), cases=cases,
                guards=guards, aba={kind: _aba(kind) for kind in ("move", "parent")})


if __name__ == "__main__":
    print(json.dumps(probe()))
