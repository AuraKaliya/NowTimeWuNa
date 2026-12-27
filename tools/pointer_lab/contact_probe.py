"""单一接收器的两路连续输入。SDK 入口单独启用。主端始终来自专用窗口的 Qt 测试鼠标。"""

from collections import Counter
from contextlib import contextmanager
import json
import os
import sys

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QUrl, qVersion
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtQml import QQmlComponent, QQmlEngine, QQmlProperty, qmlContext
from PySide6.QtTest import QTest

from .contact_mux import ContactMux
from .vector_probe import _schedules


# 宿主从一开始就有分点拖动语义。两个目标与一个原生接收器，接入器不读写宿主的命中表。
_ART = b"""import QtQuick
Window {
    width: 640; height: 400; color: "white"
    Item {
        id: art
        anchors.fill: parent
        Rectangle { x: 64; y: 76; width: 80; height: 56; color: "#a83838" }
        Rectangle { x: 468; y: 260; width: 68; height: 80; color: "#235baa" }
    }
    MultiPointTouchArea {
        anchors.fill: parent
        minimumTouchPoints: 1
        maximumTouchPoints: 2
        touchPoints: [TouchPoint {}, TouchPoint {}]
        property var active: ({})
        onPressed: points => {
            for (let p of points) {
                let item = art.childAt(p.x, p.y)
                if (item)
                    active[p.pointId] = {target: item, dx: item.x - p.x, dy: item.y - p.y}
            }
        }
        onUpdated: points => {
            for (let p of points) {
                let binding = active[p.pointId]
                if (binding) {
                    binding.target.x = p.x + binding.dx
                    binding.target.y = p.y + binding.dy
                }
            }
        }
        onReleased: points => {
            for (let p of points)
                delete active[p.pointId]
        }
        onCanceled: active = ({})
    }
}"""

_RANGE = b"""import QtQuick
import QtQuick.Controls.Basic
Window {
    width: 800; height: 200
    RangeSlider {
        x: 40; y: 50; width: 720; height: 72
        from: 0; to: 100
        first.value: 20; second.value: 80
    }
}"""


def _check(ok, reason):
    """失败时保留发生差异的位置。"""
    if not ok:
        raise RuntimeError(reason)


def _template(engine, qml):
    """只装载本文件的固定离屏夹具。"""
    c = QQmlComponent(engine)
    c.setData(qml, QUrl())
    _check(c.isReady(), c.errorString())
    return c


@contextmanager
def _scene(component):
    """逐次重建宿主，核对唯一窗口，结束时同步释放。"""
    app = QGuiApplication.instance()
    _check(not app.allWindows() and not app.mouseButtons(), "上一轮存在残留")
    w = component.create()
    w.show()
    app.processEvents()
    try:
        _check(app.allWindows() == [w] and app.focusWindow() is w, "离屏窗口归属异常")
        yield w
    finally:
        w.close()
        w.deleteLater()
        app.sendPostedEvents(w, QEvent.DeferredDelete)


def _mouse(w, phase, xy):
    """上游不绕开窗口递送。"""
    if phase == "move":
        QTest.mouseMove(w, QPoint(*xy))
    else:
        action = QTest.mousePress if phase == "down" else QTest.mouseRelease
        action(w, Qt.LeftButton, Qt.NoModifier, QPoint(*xy))


def _repeat(device):
    """无 SDK 时的负对照。保证点集与坐标，故意把 stationary 标为 updated。"""
    def send(w, samples):
        """显式提交整个测试帧。"""
        seq = QTest.touchEvent(w, device, False)
        for uid, phase, x, y in samples:
            method = {"down": seq.press, "move": seq.move, "still": seq.move, "up": seq.release}[phase]
            method(uid, QPoint(x, y), w)
        seq.commit(False)
    return send


def _active(area):
    """直接读取原生触点对象。"""
    return sorted((c.property("pointId"), round(c.property("x"), 6), round(c.property("y"), 6))
                  for c in area.children() if c.inherits("QQuickTouchPoint") and c.property("pressed"))


def _positions(items):
    """按被操作对象身份查几何，独立于发送方坐标。"""
    return [(round(item.x(), 6), round(item.y(), 6)) for item in items]


def _check_pixels(w, expected, items):
    """只在离屏夹具验证整帧。软件后端可能返回物理像素图而图像自身 DPR 仍为 1。"""
    image = w.grabWindow()
    dpr = w.devicePixelRatio()
    _check(image.size() == w.size() * dpr and not image.isNull(), "离屏帧物理尺寸错误")
    reference = QImage(image.size(), image.format())
    reference.fill(Qt.white)
    with QPainter(reference) as painter:
        for (x, y), obj in zip(expected, items):
            painter.fillRect(round(x*dpr), round(y*dpr), round(obj.width()*dpr),
                             round(obj.height()*dpr), obj.property("color"))
    _check(image == reference, f"画面内容错误 {expected}")


def _trial(template, send, strict, order, flip):
    """两端均偏心按下。每一帧检查接收、旧点抓取、每个对象实际位置和另一端保持不变。"""
    with _scene(template) as w:
        art, area = w.contentItem().childItems()
        items = art.childItems()
        origin = _positions(items)
        offsets = (((0, 0), (76, 12), (224, 16), (396, 40), (396, 40)),
                   ((0, 0), (-68, -24), (-248, -44), (-384, -68), (-384, -68)))
        anchors = [(88, 88), (508, 316)]
        mux = ContactMux(w, send, controlled=True, compare_updates=not strict)
        counts = Counter()
        trace, expected, pressed = [], origin[:], {}
        ticket = None
        for n, key in enumerate(order):
            idx = int(key == "b") ^ flip
            tick = counts[key]
            phase = ("down", "move", "move", "move", "up")[tick]
            dx, dy = offsets[idx][tick]
            xy = anchors[idx][0] + dx, anchors[idx][1] + dy
            if key == "a":
                _mouse(w, phase, xy)
            elif phase == "down":
                ticket = mux.start(*xy)
            elif phase == "move":
                mux.move(ticket, *xy)
            else:
                mux.finish(ticket)
            counts[key] += 1
            expected[idx] = origin[idx][0] + dx, origin[idx][1] + dy
            uid = 1 if key == "a" else 2
            if phase == "up":
                del pressed[uid]
            else:
                pressed[uid] = xy
            QGuiApplication.processEvents()
            got = _positions(items)
            _check(not mux.unknown and len(mux.receipts) == n+1 and got == expected
                   and _active(area) == sorted((i, *p) for i, p in pressed.items())
                   and QGuiApplication.mouseButtons() == (Qt.LeftButton if 1 in pressed else Qt.NoButton),
                   (order, n, got, expected, mux.receipts[-1:]))
            _check_pixels(w, expected, items)
            trace.append((key, phase, xy, got, mux.receipts[-1]))
        mux.close()
        return trace


def _orders(template, send, strict):
    """先固定主端目标，再交换两端。统计接收器确实收到的状态。"""
    steps = Counter()
    examples = []
    for flip in (0, 1):
        for order in _schedules():
            trace = _trial(template, send, strict, order, flip)
            steps["orders"] += 1
            steps["frames"] += len(trace)
            for *_, (_, contacts) in trace:
                if len(contacts) == 2:
                    steps["dual"] += 1
                    if all(c[-1] for c in contacts):
                        steps["two_grabs"] += 1
                    steps["still" if any(c[1] == "Stationary" for c in contacts) else "extra_update"] += 1
            if order in ("abababbbaa", "abababaabb", "bababaabab", "babababbaa"):
                examples.append(dict(order=order, flip=flip, trace=trace))
    _check(steps["orders"] == 500 and steps["frames"] == 5000 and steps["dual"] > 0
           and steps["still" if strict else "extra_update"] == steps["dual"], steps)
    return dict(counts=dict(steps), examples=examples)

def _mixed(template, device):
    """未转换原端，直接在同一工具混用鼠标和触摸。第二路离开后查原端实际续拖。"""
    with _scene(template) as w:
        art, area = w.contentItem().childItems()
        trace = []
        for uid, phase, xy in ((1, "down", (88, 88)), (1, "move", (140, 124)), (2, "down", (508, 316)),
                               (2, "move", (440, 272)), (2, "up", (440, 272)),
                               (1, "move", (260, 164)), (1, "up", (260, 164))):
            if uid == 1:
                _mouse(w, phase, xy)
            else:
                _repeat(device)(w, [(2, phase, *xy)])
            trace.append(dict(held=QGuiApplication.mouseButtons().value, active=_active(area),
                              positions=_positions(art.childItems())))
        _check(len(trace[3]["active"]) == 2 and not trace[4]["active"] and trace[4]["held"] == 1
               and trace[5]["positions"][0] == trace[1]["positions"][0] == (116, 112), trace)
        return trace


def _range_trial(template, send, first):
    """无宿主脚本的原生双滑块。相同位移，仅交换松手顺序。"""
    with _scene(template) as w:
        control, = w.contentItem().childItems()

        def value(key):
            """读控件的原生分组属性。"""
            return QQmlProperty(control, key, qmlContext(control)).read()

        centers = {}
        for uid, side in enumerate(("first", "second"), 1):
            handle = value(side + ".handle")
            centers[uid] = handle.mapToScene(QPointF(handle.width()/2, handle.height()/2)).toPoint()
        active, trace = {}, []
        other = 3 - first
        offsets = {1: 52, 2: -64}
        for uid, phase, dx in ((1, "down", 0), (1, "move", offsets[1]), (2, "down", 0),
                               (2, "move", offsets[2]), (first, "up", offsets[first]),
                               (other, "move", 2*offsets[other]), (other, "up", 2*offsets[other])):
            pt = centers[uid] + QPoint(dx, 0)
            frame = [(i, "still", *p.toTuple()) for i, p in active.items() if i != uid]
            send(w, sorted(frame + [(uid, phase, *pt.toTuple())]))
            if phase == "up":
                del active[uid]
            else:
                active[uid] = pt
            trace.append(dict(pressed=[value(k+".pressed") for k in ("first", "second")],
                              values=[round(value(k+".value"), 6) for k in ("first", "second")]))
        _check(all(trace[3]["pressed"]) and trace[3]["values"][0] > 20 and trace[3]["values"][1] < 80
               and not any(trace[-1]["pressed"]), trace)
        return trace


def _refused(fn, *args, **kwargs):
    """拒绝必须发生，不能自动重试。"""
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise RuntimeError("应拒绝的操作被接受")


def _ownership(template, send, strict):
    """主端占用时拒绝；主端接管时先结束旧笔，过期操作不得作用到下一笔。"""
    with _scene(template) as w:
        _refused(ContactMux, w, send)
        opts = dict(controlled=True, compare_updates=not strict)
        _mouse(w, "down", (88, 88))
        _refused(ContactMux, w, send, **opts)
        _mouse(w, "up", (88, 88))
        mux = ContactMux(w, send, **opts)
        _refused(ContactMux, w, send, **opts)
        _mouse(w, "down", (88, 88))
        _refused(mux.start, 84, 100)
        _refused(mux.start, 380, 104)
        _refused(mux.start, -1, 70)
        _check(len(mux.receipts) == 1, "拒绝不应有额外触点")
        _mouse(w, "up", (88, 88))
        old = mux.start(508, 316)
        _refused(mux.close)
        mux.move(old, 480, 296)
        _mouse(w, "down", (481, 295))
        _refused(mux.finish, old)
        _mouse(w, "move", (450, 266))
        _mouse(w, "up", (450, 266))
        items = w.contentItem().childItems()[0].childItems()
        _check(_positions(items) == [(64, 76), (409, 211)], "接管丢失原端修改")
        ticket = mux.start(421, 227)
        _refused(mux.move, old, 480, 260)
        mux.move(ticket, 429, 215)
        mux.finish(ticket)
        _check(_positions(items) == [(64, 76), (417, 199)], "过期凭据串入新一笔")
        mux.close()
        _mouse(w, "down", (88, 88))
        _mouse(w, "move", (100, 124))
        _mouse(w, "up", (100, 124))
        _check(_positions(items) == [(76, 112), (417, 199)], "卸载后原生鼠标不能操作")
        return mux.receipts


def _faults(template):
    """每个故障独用窗口和设备。已失效的半笔不补发，状态恢复后旧票继续拒绝。"""
    result = {}
    for mode in ("modifier", "release_shift", "opacity", "capacity", "external", "restored", "nested", "linked", "missing", "repeated"):
        with _scene(template) as w:
            device = QTest.createTouchDevice()
            mux = ContactMux(w, _repeat(device), controlled=True)
            area = w.contentItem().childItems()[1]
            if mode == "modifier":
                QTest.mousePress(w, Qt.RightButton, Qt.ControlModifier, QPoint(20, 20))
                _refused(mux.start, 508, 316)
                _check(QGuiApplication.keyboardModifiers() == Qt.ControlModifier, "清掉主端修饰键")
                QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, QPoint(20, 20))
            elif mode == "release_shift":
                _mouse(w, "down", (88, 88))
                QTest.mouseRelease(w, Qt.LeftButton, Qt.ShiftModifier, QPoint(88, 88))
                _refused(mux.start, 508, 316)
                _check(QGuiApplication.keyboardModifiers() == Qt.ShiftModifier, "丢失主端修饰键")
                QTest.keyRelease(w, Qt.Key_Shift)
            elif mode == "repeated":
                _mouse(w, "down", (88, 88))
                try:
                    mux.start(508, 316)
                except RuntimeError:
                    pass
                _check(mux.unknown and len(mux.receipts) == 2, "重复 Updated 未被严格核验识别")
                _mouse(w, "up", (88, 88))
            elif mode in ("nested", "linked"):
                target = w.contentItem().childItems()[0].childItems()[1]
                ticket = mux.start(508, 316)
                seen = []

                def interfere():
                    """模拟同一同步通知链中，另一参与者把正在移动的目标额外推开。"""
                    seen.append(target.x())
                    if len(seen) == 1:
                        if mode == "linked":
                            other.setX(other.x() + 48)
                        else:
                            target.setX(target.x() + 48)

                other = w.contentItem().childItems()[0].childItems()[0]
                target.xChanged.connect(interfere)
                try:
                    mux.move(ticket, 496, 308)
                except RuntimeError:
                    pass
                if mode == "linked":
                    _check(mux.unknown and seen == [456] and other.x() == 112, "非操作对象联动误判")
                else:
                    _check(mux.unknown and seen == [456, 504] and target.x() == 504, "同轴重入误判")
                _refused(mux.finish, ticket)
            elif mode == "missing":
                area.removeEventFilter(mux)
                try:
                    mux.start(508, 316)
                except RuntimeError:
                    pass
                _check(mux.unknown and bool(_active(area)), "收件不明不能当作未执行")
            else:
                ticket = mux.start(508, 316)
                if mode == "opacity":
                    area.setOpacity(.5)
                    area.setOpacity(1)
                elif mode in ("external", "restored"):
                    target = w.contentItem().childItems()[0].childItems()[1]
                    target.setX(400)
                    if mode == "restored":
                        target.setX(468)
                    _refused(mux.move, ticket, 496, 308)
                    _check(target.x() == (468 if mode == "restored" else 400), "覆盖了外部移动")
                else:
                    area.setProperty("maximumTouchPoints", 1)
                    area.setProperty("maximumTouchPoints", 2)
                _refused(mux.move, ticket, 510, 306)
            count = len(mux.receipts)
            _refused(mux.start, 508, 316)
            _check(mux.unknown and count == len(mux.receipts), "不确定状态误恢复")
            result[mode] = dict(receipts=count, active=_active(area))
    return result


def main():
    """默认只跑 PySide6 对照。指定 native 后才使用额外构建的同版本完整触点测试组件。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software", QT_QUICK_BACKEND="software",
                    QML_DISABLE_DISK_CACHE="1", QML_NO_TOUCH_COMPRESSION="1")
    if (QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items())
            or sys.argv[1:] not in ([], ["native"])):
        raise RuntimeError("需要专用 Qt 软件离屏进程")
    strict = bool(sys.argv[1:])
    QGuiApplication.setAttribute(Qt.AA_SynthesizeMouseForUnhandledTouchEvents, False)
    app = QGuiApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and not app.allWindows(), "预期无窗口")
    if strict:
        from .contact_lab import load
        send = load()
    else:
        send = _repeat(QTest.createTouchDevice())
    engine = QQmlEngine()
    art, slider = _template(engine, _ART), _template(engine, _RANGE)
    mixed = _mixed(art, QTest.createTouchDevice())
    ranges = [_range_trial(slider, send, side) for side in (1, 2)]
    _check(ranges[0][4]["pressed"] == [False, True] and ranges[0][5]["values"][1] < ranges[0][3]["values"][1]
           and ranges[1][4]["pressed"] == [False, True] and ranges[1][4]["values"][0] == ranges[1][3]["values"][1],
           ranges)
    ownership = _ownership(art, send, strict)
    orders = _orders(art, send, strict)
    faults = _faults(art)
    _check(not app.allWindows() and not app.mouseButtons(), "离屏宿主存在残留")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), scale=app.primaryScreen().devicePixelRatio(),
                          strict=strict,
                          mixed=mixed, ranges=ranges, ownership=ownership, faults=faults, **orders), allow_nan=False))


if __name__ == "__main__":
    main()
