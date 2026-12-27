"""单工具 Qt Quick 专项。测量原窗口、真实作品、独立输入接收端和使用后残留。"""

from contextlib import contextmanager
from itertools import product
import json
from math import cos, radians, sin
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QUrl, qVersion
from PySide6.QtGui import QColor, QGuiApplication, QInputDevice, QPointingDevice, QUndoStack
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest
from shiboken6 import isValid

from .private_drag import SingleToolStartup
from .quick_probe import _cache, _deliver
from .vector_fixture import _BOARDS, _body, _COLORS, _require
from .vector_probe import _owner, _schedules, _PHASES, _plus


_DELTAS = (((0, 0), (19, 14), (25, -16), (-13, 26), (-13, 26)),
           ((0, 0), (-23, 12), (-11, 26), (16, 21), (16, 21)))


def _shapes(primary):
    """第二种原宿主直接编辑实心菱形，无控制点、路径绑定或其它输入逻辑。"""
    pieces = []
    for i, (x, y) in enumerate(_BOARDS["curve"][0]):
        pieces.append(f"""
            Shape {{
                x: {x}; y: {y}; width: 36; height: 36
                ShapePath {{
                    fillColor: "{_COLORS[i]}"; strokeColor: "transparent"
                    startX: 0; startY: 18
                    PathLine {{x: 18; y: 0}}
                    PathLine {{x: 36; y: 18}}
                    PathLine {{x: 18; y: 36}}
                    PathLine {{x: 0; y: 18}}
                }}
                {"DragHandler {}" if i == primary else ""}
            }}
        """)
    return "".join(pieces)


def _tools(w):
    """只计数原宿主的原生工具，与独立接收端分开。"""
    return [i for i in w.findChildren(QObject) if i.inherits("QQuickPointerHandler")]


class _Work:
    """只由验收方读取布局声明与合成作品。接入方不接收作品、工具或期望值。"""

    def __init__(self, w, kind, angle, scale):
        self.w, self.kind, self.angle, self.scale = w, kind, angle, scale
        parent, = w.contentItem().childItems()
        self.nodes = parent.childItems()
        self.path = None
        if kind != "shapes":
            shape = self.nodes.pop(0)
            self.path = shape.children()[0].children()[0]
        self.original = [i.position().toTuple() for i in self.nodes]
        self.width = self.nodes[0].width()
        self.tool, = _tools(w)

    def project(self, pos):
        """独立算出手势中心点。不复用框架的坐标反算。"""
        dx, dy = pos[0]+self.width/2-384, pos[1]+self.width/2-256
        angle = radians(self.angle)
        return (384+self.scale*(dx*cos(angle)-dy*sin(angle)), 256+self.scale*(dy*cos(angle)+dx*sin(angle)))

    def anchor(self, index):
        """原始事件为整数窗口坐标。"""
        return tuple(map(round, self.project(self.original[index])))

    def predict(self, start, delta):
        """用声明角度独立核对两路原生位置。"""
        a = radians(self.angle)
        return (start[0]+(delta[0]*cos(a)+delta[1]*sin(a))/self.scale,
                start[1]+(delta[1]*cos(a)-delta[0]*sin(a))/self.scale)

    def signature(self):
        """不能留下新的工具、鼠标接收标记、焦点、对象关系或私有子项。"""
        return (self.w.activeFocusItem(), self.w.isActive(), tuple(_tools(self.w)),
                tuple((o, o.parentItem(), tuple(o.childItems()), tuple(o.children()),
                       o.acceptedMouseButtons(), o.acceptTouchEvents(), o.acceptHoverEvents()) for o in self.nodes))

    def check(self, expected, *, pixels):
        """先核对真实作品的位移和路径数据，再对照实际画面。"""
        for node, goal in zip(self.nodes, expected, strict=True):
            _require(all(abs(a-b)<1e-7 for a, b in zip(node.position().toTuple(), goal)), "节点位置不符")
        path = self.path.property("path") if self.path else None
        if path:
            values = [float(t) for t in path.split() if t not in ("M", "C", "L", "Z")]
            centers = [v+self.width/2 for pair in expected for v in pair]
            _require(all(abs(x-y)<1e-7 for x, y in zip(values, centers, strict=True)), "作品路径未跟随移动")
        if pixels:
            image = self.w.grabWindow()
            _require(not image.isNull(), "离屏画布未渲染")
            for i, pos in enumerate(expected):
                x, y = self.project(pos)
                color = image.pixelColor(round(x*image.width()/768), round(y*image.height()/512))
                _require(color == QColor(_COLORS[i]), "真实图形中心像素不符合预期")
        return path


@contextmanager
def _host(kind="curve", variant=0, primary=1):
    """两种框架启动入口都只有一个原生拖动处理器，无历史栈或私有插件接口。"""
    app = QGuiApplication.instance()
    if (app is None or app.platformName() != "offscreen" or os.environ.get("QT_QUICK_BACKEND") != "software"
            or os.environ.get("QML_DISABLE_DISK_CACHE") != "1"):
        raise RuntimeError("只允许专用离屏进程")
    angle, scale = ((0, 1), (27, 0.75))[variant]
    body = _shapes(primary) if kind == "shapes" else _body(kind, variant, primary=primary)
    qml = f"""
        import QtQuick
        import QtQuick.Shapes
        Window {{
            width: 768; height: 512; color: "white"
            Item {{
                width: 768; height: 512; rotation: {angle}; scale: {scale}
                {body}
            }}
        }}
    """.encode()
    if kind == "shapes":
        engine = QQmlApplicationEngine()
        engine.loadData(qml)
        window, = engine.rootObjects()
    else:
        engine = QQmlEngine()
        component = QQmlComponent(engine)
        component.setData(qml, QUrl())
        _require(component.isReady(), component.errorString())
        window = component.create()
    try:
        window.show()
        app.processEvents()
        yield _Work(window, kind, angle, scale)
    finally:
        if isValid(window):
            window.close()
            window.deleteLater()
            app.sendPostedEvents(window, QEvent.DeferredDelete)


def _trial(startup, kind, variant, reverse, order, *, record=False):
    """按真实交错时刻申请和释放工具，原端事件完全由宿主接收。"""
    a, b = (2, 1) if reverse else (1, 2)
    with _host(kind, variant, a) as work:
        w, user = work.w, work.tool
        sig = work.signature()
        tick = [0, 0]
        expected = list(work.original)
        both = joined = left = False
        session = None
        frames = []

        def read(action, point=()):
            """用实际命中、工具、画面和原端设置核验，隐藏接收端不参与作品渲染。"""
            _require(work.signature() == sig and QGuiApplication.focusWindow() is w, "原端被接管或留下额外状态")
            surface = session.surface if session else None
            if surface:
                _require(not surface.window.isVisible() and not surface.window.isExposed()
                         and not surface.window.isActive() and surface.tool is not user
                         and surface.tool.property("target") is work.nodes[b]
                         and surface.tool.parent().window() is surface.window
                         and surface.window.contentItem().childItems() == [], "第二路触碰原端或复制了图形")
            path = work.check(expected, pixels=record or action in ("start", "peer up", "user up"))
            held = [bool(user.property("active")), bool(surface and surface.tool.property("active"))]
            _require(held == [2 <= n < 5 for n in tick], "原生抓取时机错误")
            if record:
                frames.append(dict(action=action, point=point, active=held, native=len(_tools(w)),
                                   local=bool(surface), path=path, nodes=[o.position().toTuple() for o in work.nodes]))
            return all(held)

        read("start")
        for label in order:
            side = int(label == "b")
            index = b if side else a
            n = tick[side]
            delta = _DELTAS[side][n]
            pos = _plus(work.anchor(index), delta)
            if side:
                before = _cache()
                if not n:
                    joined = bool(user.property("active"))
                    session = startup.acquire(pos)
                    _require(session is not None, "未能接入单工具")
                    f = session.flow
                    f.press(pos)
                    receiver = session.surface
                else:
                    f.advance(f.ticket, pos, release=n == 4)
                _require(f.status == ("complete" if n == 4 else "active") and _cache() == before,
                         f"原生操作未确认 {kind} {variant} {order} {n} {f.status}")
                if n == 4:
                    left = bool(user.property("active"))
                    _require(sum(session.user_events) == order[order.index("b"):order.rindex("b")].count("a"),
                             "事件被重复投递")
                    _require(session.peer_events == [1, 3, 1] and session.surface is None, "私有收件异常")
                    session.close()
                    session = None
                    _require(all(not isValid(o) for o in (receiver.window, receiver.device, receiver.tool,
                                                          receiver.control, receiver.component))
                             and QGuiApplication.allWindows() == [w], "退出后存在残留接收端")
            else:
                _owner(w, _PHASES[n], pos)
                _require(session is None or session.flow.observe(), "用户操作暂停了无冲突手势")
            tick[side] += 1
            expected[index] = work.predict(work.original[index], delta)
            both |= read(("peer" if side else "user")+" "+_PHASES[n], pos)
        _require(not user.property("active") and tick == [5, 5], "未完成两路真实操作")
        return dict(kind=kind, order=order, primary=a, target=b, width=work.width, angle=work.angle,
                    scale=work.scale, together=both, joined=joined, left=left, frames=frames)


def _residue():
    """对照直接把临时处理器挂到目标上的后果。只在一次性自建作品内操作。"""
    with _host() as work:
        target = work.nodes[2]
        start = target.acceptedMouseButtons()
        engine = QQmlEngine()
        component = QQmlComponent(engine)
        component.setData(b"import QtQuick\nDragHandler {}", QUrl())
        raw = component.createWithInitialProperties({"parent": target, "target": target})
        held = target.acceptedMouseButtons()
        raw.deleteLater()
        QGuiApplication.sendPostedEvents(raw, QEvent.DeferredDelete)
        after = target.acceptedMouseButtons()
        _require(not isValid(raw) and start == Qt.NoButton and after == held != start, "重新评估直接挂载的残留")
        return [int(v.value) for v in (start, held, after)]


def _held(startup):
    """用离屏 QTest 让主端按键缓存持续为按下。重复创建、移动和释放，不让原手势中断。"""
    with _host() as work:
        w, anchor = work.w, work.anchor(1)
        start, sig, tools = work.anchor(2), work.signature(), []
        QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(*anchor))
        try:
            for i in range(24):
                user = _plus(anchor, (20+i, 18))
                QTest.mouseMove(w, QPoint(*user))
                _require(work.tool.property("active") and _cache() == [Qt.LeftButton.value, 0], "主端未保持按住")
                pos = _plus(start, (21, -13)) if i%2 else start
                end = start if i%2 else _plus(start, (21, -13))
                s = startup.acquire(pos)
                _require(s is not None, "未在主端持续按住时获得私有工具")
                t = s.flow.press(pos)
                tools.append(s.surface.tool)
                t = s.flow.advance(t, end)
                user = _plus(user, (0, 5))
                QTest.mouseMove(w, QPoint(*user))
                _require(s.flow.observe(), "独立主端拖动未确认")
                s.flow.advance(t, end, release=True)
                _require(s.flow.status == "complete" and s.user_events == [0, 1, 0], "重复启动导致事件串扰")
                s.close()
                _require(work.signature() == sig and work.tool.property("active")
                         and _cache()[0] == Qt.LeftButton.value and not any(map(isValid, tools))
                         and QGuiApplication.allWindows() == [w], "原端手势丢失或私有工具残留")
                _require(work.nodes[2].position().toTuple() == (end[0]-12, end[1]-12)
                         and work.nodes[1].position().toTuple() == (user[0]-12, user[1]-12),
                         "持续输入期间原始位置错误")
        finally:
            QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(*user))
        _require(not _cache()[0] and not work.tool.property("active"), "原端无法正常释放")
        return len(tools)


def _refuse(startup, case):
    """接入前的潜在占用、工具限制和作品历史均不能被从无历史入口绕过。"""
    from PySide6.QtQml import QQmlProperty, qmlContext
    with _host() as work:
        w, p = work.w, work.anchor(2)
        b = work.nodes[2]
        button = None
        if case in ("held", "right"):
            button = Qt.LeftButton if case == "held" else Qt.RightButton
            QTest.mousePress(w, button, Qt.NoModifier, QPoint(*p))
        elif case == "other":
            _owner(w, "down", p)
        elif case == "primary":
            p = work.anchor(1)
        elif case == "axis":
            _require(QQmlProperty(work.tool, "xAxis.enabled", qmlContext(work.tool)).write(False),
                     "未启用真实轴限制")
        elif case == "history":
            stack = QUndoStack(w)
        elif case == "layer":
            b.setScale(0.9)
        else:
            raise ValueError(case)
        try:
            _require(startup.acquire(p) is None, "错误准入 "+case)
            work.check(work.original, pixels=False)
        finally:
            if button:
                QTest.mouseRelease(w, button, Qt.NoModifier, QPoint(*p))
            if case == "other":
                _owner(w, "up", p)


def _interrupt(startup, case):
    """改变证据、用户接管、空间冲突和同步回调均按实际副作用分开核对。"""
    from PySide6.QtQuick import QQuickItem
    with _host() as work:
        w, p = work.w, work.anchor(2)
        a, b = work.nodes[1:3]
        end = _plus(p, (-32, 45))
        if case == "cross":
            end = work.anchor(1)
        if case == "cover":
            cover = QQuickItem(a.parentItem())
            cover.setPosition(QPointF(end[0]-5, end[1]-5))
            cover.setSize(a.size())
            cover.setAcceptedMouseButtons(Qt.LeftButton)
        s = startup.acquire(p)
        _require(s is not None, "中断前未能接入 "+case)
        f = s.flow
        t = f.press(p)
        _require(t is not None, "未发送独立按下")
        tool = s.surface.tool
        if case == "lost":
            QObject.disconnect(s.links[0])
        elif case == "aba":
            x = b.x()
            b.setX(x+4)
            b.setX(x)
        elif case == "primary_aba":
            def disturb():
                """模拟同步回调内临时改写另一节点。"""
                x = a.x()
                a.setX(x-5)
                a.setX(x)
            b.xChanged.connect(disturb)
        elif case == "takeover":
            _owner(w, "down", p)
            _owner(w, "up", p)
        elif case == "stop":
            t = f.advance(t, end)
            _require(t and f.cancel(t), "取消未生效")
        elif case == "history":
            stack = QUndoStack(w)
        elif case == "parent":
            b.parentItem().setRotation(12)
            b.parentItem().setRotation(0)
        elif case not in ("cross", "cover"):
            raise ValueError(case)
        f.advance(t, end)
        _require(f.status not in ("active", "complete") and not f.ticket and not isValid(tool)
                 and not f.advance(t, end, release=True) and not s.surface, "冲突后旧输入继续 "+case)
        expected = list(work.original)
        if case in ("primary_aba", "stop"):
            expected[2] = _plus(expected[2], (-32, 45))
        work.check(expected, pixels=False)
        _require(a.acceptedMouseButtons() != Qt.NoButton and b.acceptedMouseButtons() == Qt.NoButton,
                 "退出后鼠标设置改变")
        s.close()
        return f.status


@contextmanager
def _constrained(case):
    """用符合公开 QML 规范的固定声明对照不同布局来源，普通用户端始终只有一个工具。"""
    statements = {
        "x": "x: parent.width/2; y: 100",
        "y": "x: 300; y: parent.height/3",
        "edge": "anchors.left: parent.left; anchors.leftMargin: 300; y: 100",
        "center": "anchors.centerIn: parent",
        "binding": 'y: 100; Binding on x { value: canvas.width/2 }',
        "transform": "x: 300; y: 100; transform: Scale { xScale: 3; yScale: 1 }",
        "row": "y: 100",
        "later": "x: 300; y: 100",
    }
    base = "Row" if case == "row" else "Item"
    qml = f"""
        import QtQuick
        Window {{
            width: 600; height: 360
            {base} {{
                id: canvas; width: 600; height: 360
                Rectangle {{ width: 40; height: 40; y: 100; DragHandler {{}} }}
                Rectangle {{ id: node; width: 40; height: 40; {statements[case]} }}
            }}
        }}
    """
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(qml.encode(), QUrl())
    _require(component.isReady(), component.errorString())
    w = component.create()
    try:
        w.show()
        QGuiApplication.processEvents()
        node = w.contentItem().childItems()[0].childItems()[1]
        yield node, node.mapToScene(QPointF(15, 15)).toPoint().toTuple()
    finally:
        w.close()
        w.deleteLater()
        QGuiApplication.sendPostedEvents(w, QEvent.DeferredDelete)


def _layout_guard(startup, case):
    """拒绝必须发生在任何可能破坏原绑定的位移之前。拒绝后复查原有布局仍生效。"""
    from PySide6.QtQml import QQmlExpression, qmlContext
    with _constrained(case) as (node, point):
        before = node.position()
        s = startup.acquire(point)
        if case == "later":
            _require(s is not None, "自由位置对照未能启动")
            t = s.flow.press(point)
            # 已按下、尚未移动时变成同值表达式。坐标信号本身看不出状态变化。
            change = QQmlExpression(qmlContext(node), node, "x = Qt.binding(function(){return canvas.width / 2})")
            change.evaluate()
            _require(not change.hasError() and startup.binding_check(node) == (True, False), "未启用同值绑定")
            s.flow.advance(t, _plus(point, (26, 13)))
            _require(s.flow.status == "unknown" and not s.surface and s.peer_events == [1, 0, 0],
                     "绑定改变后仍然写入")
            s.close()
        else:
            _require(s is None, "接受了布局约束 "+case)
        _require(node.position() == before, "仅观察时即改变位置")
        node.parentItem().setWidth(740)
        node.parentItem().setHeight(420)
        QGuiApplication.processEvents()
        if case in ("x", "later", "binding"):
            _require(node.x() == 370, "原有横向关联丢失")
        if case == "y":
            _require(node.y() == 140, "原有纵向关联丢失")
        if case == "center":
            _require(node.position() == QPointF(350, 190), "居中关系丢失")


def verified_bindings():
    """单独运行可选 QtBase 元属性核对。常规离线测试不加载该构建产物。"""
    from .bindable import load
    if QGuiApplication.instance() or os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("需要单独的离屏进程")
    app = QGuiApplication([])
    startup = SingleToolStartup(allow_free_positions=True, binding_check=load())
    refused = ("edge", "center", "binding", "transform", "row", "x", "y", "later")
    for case in refused:
        _layout_guard(startup, case)
    examples = [_trial(startup, kind, variant, flip, "aabbbbbaaa")
                for kind, variant, flip in product(("curve", "polygon", "shapes"), (0, 1), (False, True))]
    startup.close()
    _require(not app.allWindows() and all(r["joined"] and r["left"] for r in examples), "独立层退出异常")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), refused=refused, trials=len(examples))))


def _lifetime(startup, case):
    """接管或关闭后立即释放临时工具，不等下一次请求，也不从窗口关闭推断已保存。"""
    with _host() as work:
        w, p = work.w, work.anchor(2)
        s = startup.acquire(p)
        f = s.flow
        t = f.press(p)
        ref = s.surface
        if case == "reentry":
            work.nodes[2].xChanged.connect(lambda: _owner(w, "down", p))
        f.advance(t, _plus(p, (-21, 17)))
        if case == "close":
            w.close()
        elif case == "delete":
            w.deleteLater()
            QGuiApplication.sendPostedEvents(w, QEvent.DeferredDelete)
        elif case == "reentry":
            _owner(w, "up", p)
        _require(not f.ticket and f.status == "unknown" and not s.surface and not isValid(ref.tool)
                 and not isValid(ref.window) and not f.advance(t, p), "失去宿主后仍保留私有工具")
        s.close()


def _guards(startup):
    """独立对照的未提交位移不能被报告为完整撤销。"""
    denied = ("held", "right", "other", "primary", "axis", "history", "layer")
    for case in denied:
        _refuse(startup, case)
    interruptions = {case: _interrupt(startup, case)
                     for case in ("lost", "aba", "primary_aba", "takeover", "stop", "parent", "history",
                                  "cross", "cover")}
    layouts = ("edge", "center", "binding", "transform", "row")
    for case in layouts:
        _layout_guard(startup, case)
    exits = ("close", "delete", "reentry")
    for case in exits:
        _lifetime(startup, case)
    return dict(denied=denied, layouts=layouts, interruptions=interruptions, exits=exits, repeated=_held(startup))


def main():
    """只操作本次离屏进程，输出不含用户作品、路径或输入记录。"""
    required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software",
                "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"}
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("需要自建专用离屏进程")
    app = QGuiApplication([])
    disabled = SingleToolStartup()
    with _host() as work:
        _require(not disabled.acquire(work.anchor(2)), "未经启动授权")
        scale = work.w.devicePixelRatio()
    disabled.close()
    direct = _residue()
    startup = SingleToolStartup(allow_free_positions=True)
    guards = _guards(startup)
    kinds = ("curve", "polygon", "shapes")
    examples = [_trial(startup, kind, variant, flip, order, record=True)
                for kind, variant, flip, order in product(kinds, (0, 1), (False, True),
                                                         ("aabbbbbaaa", "abababaabb"))]
    rows = [_trial(startup, kinds[i%3], (i//3)%2, bool((i//6)%2), order) for i, order in enumerate(_schedules())]
    stats = {k: sum(row[k] for row in rows) for k in ("together", "joined", "left")}
    stats["both"] = sum(row["joined"] and row["left"] for row in rows)
    startup.close()
    _require(not app.allWindows(), "残留的离屏窗口")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=scale, direct=direct,
                          orders=len(rows), stats=stats, guards=guards, examples=examples)))


if __name__ == "__main__":
    main()
