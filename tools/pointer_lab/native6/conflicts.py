"""Qt 6 原生图元冲突回归。主端均走视口。重入发生在 Qt 的真实场景事件过滤器内。"""
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView

from .. import graphics_probe as original


def _check(value):
    """任何一帧不符都使整个实验失败。"""
    if not value:
        raise RuntimeError("接管、基准表或事件后位置不符")


def _refused(callback):
    """拒绝还需由调用方独立验证未写入及资源回收。"""
    try:
        callback()
    except RuntimeError:
        return
    raise RuntimeError("失效操作仍被接收")


class _Interrupt(QGraphicsRectItem):
    """在外层移动被图元处理前同步引入主端输入或选择变化。"""

    action = None

    def sceneEventFilter(self, watched, event):
        """一次性触发，防止嵌套输入重复触发。"""
        if self.action and event.type() == QEvent.GraphicsSceneMouseMove:
            operation, self.action = self.action, None
            operation()
        return False


def _case(library, adapter, kind):
    """用标准图元和同一视口复验。每例使用新场景，不依赖前例结束状态。"""
    app = QApplication.instance()
    scene = QGraphicsScene(0, 0, 360, 210)
    view = QGraphicsView(scene)
    devices = [original._device(i) for i in range(2)]
    a, b, c = (scene.addRect(0, 0, 40, 40) for _ in range(3))
    for item, x in zip((a, b, c), (50, 230, 145)):
        item.setPos(x, 70)
        item.setFlag(QGraphicsItem.ItemIsMovable)
    c.setFlag(QGraphicsItem.ItemIsSelectable)
    view.resize(400, 250)
    view.show()
    app.processEvents()
    router = adapter(library, [view], devices, "default" if kind == "viewport" else "mixed")
    hook = _Interrupt()
    scene.addItem(hook)
    b.installSceneEventFilter(hook)

    def mouse(actor, phase, x, y):
        """按视口映射生成局部鼠标事件，不注册设备。"""
        pos = view.mapFromScene(QPointF(x, y))
        return QMouseEvent(original._TYPES[phase][0], pos, view.viewport().mapToGlobal(pos),
                           Qt.NoButton if phase == "move" else Qt.LeftButton,
                           Qt.NoButton if phase == "up" else Qt.LeftButton, Qt.NoModifier, devices[actor])

    def primary(phase, x, y):
        """从真实 Qt 视口入口分发主端事件。"""
        app.sendEvent(view.viewport(), mouse(0, phase, x, y))

    def write(token, index, phase, y):
        """使用准备时的手势及排队序号。"""
        router.submit(token, index, mouse(1, phase, 250, y))

    def selection():
        """短暂选区变化也应撤销旧操作。"""
        c.setSelected(True)
        c.setSelected(False)

    def fail():
        """验证异常返回后原表仍可操作。"""
        raise RuntimeError("受控回调错误")

    down = mouse(1, "down", 250, 90)
    try:
        if kind == "viewport":
            # 两路从视口同步进入。重入接管不能把预期撤销错误地记成未知写入。
            def post(phase, y):
                """每一帧均从视口处理，不模拟异步队列。"""
                app.sendEvent(view.viewport(), mouse(1, phase, 250, y))
                router.after_event()

            post("down", 90)
            post("move", 110)
            _check(b.pos() == QPointF(230, 90) and router.tables.counts() == (0, 0, 1))
            hook.action = lambda: primary("down", 250, 110)
            post("move", 130)
            _check(not router.held and scene.mouseGrabberItem() is b and b.pos() == QPointF(230, 90))
            primary("up", 250, 110)
            post("up", 130)
            _check(not router.tokens and router.tables.counts() == (0, 0, 0))
            post("down", 110)
            post("move", 140)
            post("up", 140)
            _check(b.pos() == QPointF(230, 120) and router.tables.counts() == (0, 0, 0)
                   and scene.mouseGrabberItem() is None and not router.held and not router.tokens)
            return
        token = router.prepare(view, down)
        if kind == "queued":
            primary("down", 250, 90)
            _check(scene.mouseGrabberItem() is b)
            primary("up", 250, 90)
            _refused(lambda: router.submit(token, 0, down))
            _check(not router.held and not router.tokens and b.pos() == QPointF(230, 70))
            token = router.prepare(view, down)
        router.submit(token, 0, down)
        write(token, 1, "move", 110)
        _check(b.pos() == QPointF(230, 90) and router.tables.counts() == (0, 0, 1))
        if kind in ("nested_move", "error"):
            primary("down", 70, 90)
            primary("move", 90, 90)
            _check(a.pos() == QPointF(70, 70) and router.tables.counts() == (1, 0, 1))
            if kind == "error":
                _refused(lambda: router.tables.run(2, fail))
                _refused(lambda: router.tables.run(2, lambda: router.tables.run(1, lambda: None)))
                _check(router.tables.counts() == (1, 0, 1))
            hook.action = lambda: primary("move", 110, 90)
            write(token, 2, "move", 130)
            _check(hook.action is None and scene.mouseGrabberItem() is a and a.pos() == QPointF(90, 70)
                   and b.pos() == QPointF(230, 110) and router.tables.counts() == (1, 0, 1))
            write(token, 3, "up", 130)
            _check(router.tables.counts() == (1, 0, 0))
            primary("move", 130, 90)
            _check(a.pos() == QPointF(110, 70))
            primary("up", 130, 90)
        elif kind in ("queued", "renew"):
            write(token, 2, "up", 110)
            new_down = mouse(1, "down", 250, 110)
            current = router.prepare(view, new_down)
            router.submit(current, 0, new_down)
            _refused(lambda: write(token, 3, "move", 170))
            _refused(lambda: write(token, 4, "up", 170))
            _check(b.pos() == QPointF(230, 90))
            write(current, 1, "move", 130)
            _check(b.pos() == QPointF(230, 110))
            write(current, 2, "up", 130)
        else:
            if kind == "nested_press":
                hook.action = lambda: primary("down", 250, 110)
            elif kind == "nested_selection":
                hook.action = selection
            elif kind == "selection":
                selection()
            elif kind == "takeover":
                primary("down", 250, 110)
            elif kind == "overlay":
                overlay = scene.addRect(230, 90, 40, 40)
                overlay.setZValue(100)
                overlay.setAcceptedMouseButtons(Qt.NoButton)
                _check(view.itemAt(view.mapFromScene(QPointF(250, 110))) is overlay)
                primary("down", 250, 110)
                _check(scene.mouseGrabberItem() is b)
                primary("up", 250, 110)
            elif kind == "detached":
                scene.removeItem(b)
            elif kind == "view":
                view.scale(1.25, 1.25)
            elif kind == "sequence":
                _refused(lambda: write(token, 3, "move", 130))
            else:
                raise ValueError(kind)
            _refused(lambda: write(token, 2, "move", 130))
            _refused(lambda: write(token, 3, "up", 130))
            _check(hook.action is None and b.pos() == QPointF(230, 90) and not router.tokens
                   and not router.held and router.tables.counts() == (0, 0, 0))
            if kind in ("takeover", "nested_press"):
                _check(scene.mouseGrabberItem() is b)
                primary("move", 275, 110)
                _check(b.pos() == QPointF(255, 90) and router.tables.counts() == (1, 0, 0))
                primary("up", 275, 110)
        _check(router.tables.counts() == (0, 0, 0) and not router.tokens and not router.held
               and scene.mouseGrabberItem() is None and not scene.selectedItems()
               and c.pos() == QPointF(145, 70) and not router.error)
    finally:
        router.close()
        view.close()
        view.setScene(None)
        scene.clear()


def run(library, adapter):
    """各反例与主矩阵分开记录。"""
    kinds = ("queued", "renew", "takeover", "selection", "nested_move", "nested_press",
             "nested_selection", "error", "detached", "view", "sequence", "overlay", "viewport")
    for kind in kinds:
        try:
            _case(library, adapter, kind)
        except Exception as exc:
            raise RuntimeError(kind) from exc
    return kinds
