"""Qt Quick 公开属性对照。一个现有 DragHandler 操作两个图形，比较串行与双设备交错。"""

from collections import Counter
from itertools import product
import json
import os

from PySide6.QtCore import QEvent, QObject, Qt, QUrl, qVersion
from PySide6.QtGui import QColor, QGuiApplication, QImage, QInputDevice, QPainter, QPointingDevice, QVector2D
from PySide6.QtQml import QQmlComponent, QQmlEngine, QQmlProperty, qmlContext
from PySide6.QtQuick import QQuickWindow

from .quick_probe import _cache, _deliver
from .vector_probe import _schedules


_SCENE = b"""
import QtQuick
Window {
    width: 640; height: 440; color: "white"
    Item {
        anchors.fill: parent
        Rectangle { id: first; x: 80; y: 64; width: 80; height: 68; color: "red" }
        Rectangle { x: 480; y: 304; width: 80; height: 68; color: "blue" }
        DragHandler { target: first }
    }
}
"""
_HOME = ((80, 64), (480, 304))
_DELTA = (((0, 0), (32, 26), (61, -13), (53, 32), (53, 32)),
          ((0, 0), (-30, 13), (-55, -21), (-70, 24), (-70, 24)))
_PHASE = ("down", "move", "move", "move", "up")
_FIELDS = ("target", "persistentTranslation", "active", "activeTranslation", "centroid.id",
           "centroid.device", "centroid.scenePosition", "centroid.scenePressPosition")
_MODES = ("switch", "restore", "persistent")
_CHECKS = ("geometry", "centers", "pixels", "capture", "centroid", "translation", "primary", "continuation", "cache")


def _check(ok, reason):
    """检查实验前提和已知反例。框架行为变化后应重新评估。"""
    if not ok:
        raise RuntimeError(reason)


def _plus(left, right):
    """仅由轨迹与独立几何检查方使用。"""
    return left[0]+right[0], left[1]+right[1]


class _Switch:
    """只按真实按下命中选择图元。使用同一个工具，不直接调整任何图形坐标或重发原端输入。"""

    def __init__(self, window, devices, mode):
        self.window = window
        self.devices = devices
        self.mode = mode
        self.area, = window.contentItem().childItems()
        self.tool, = [c for c in window.findChildren(QObject) if c.inherits("QQuickPointerHandler")]
        _check(self.tool.inherits("QQuickDragHandler") and self.tool.parent() is self.area, "需要单个现有工具")
        self.held = [None, None]
        self.translation = [QVector2D(), QVector2D()]

    def send(self, actor, phase, point, stamp):
        """先按设备切换目标。两个恢复组在第二路帧返回前还原原端目标，最后一组额外还原累计量。"""
        tool = self.tool
        if phase == "down":
            target = self.area.childAt(*point)
            _check(target is not None and target not in self.held, "原生按下未命中独立图形")
            self.held[actor] = target
        previous = tool.property("target")
        saved = tool.property("persistentTranslation")
        restore = actor == 1 and self.mode in ("restore", "persistent")
        translate = actor == 1 and self.mode == "persistent"
        if self.mode != "unchanged":
            _check(tool.setProperty("target", self.held[actor]), "目标切换失败")
        if translate:
            _check(tool.setProperty("persistentTranslation", self.translation[actor]), "累计位移设置失败")
        try:
            return _deliver(self.window, self.devices[actor], Qt.LeftButton, Qt.NoModifier, phase, point, stamp)
        finally:
            if translate:
                self.translation[actor] = tool.property("persistentTranslation")
                _check(tool.setProperty("persistentTranslation", saved), "累计位移恢复失败")
            if restore:
                _check(tool.setProperty("target", previous), "目标恢复失败")
            if phase == "up":
                self.held[actor] = None


class _Watch:
    """核对每个设备实际收到的被动和独占抓取，不能用共享 active 推断双方均有捕获。"""

    def __init__(self, router):
        self.router = router
        tool = router.tool
        context = qmlContext(tool)
        self.props = {key: QQmlProperty(tool, key, context) for key in _FIELDS}
        _check(all(prop.isValid() for prop in self.props.values()), "原生工具属性不全")
        self.passive, self.exclusive = set(), set()
        self.events = []
        self.link = tool.grabChanged.connect(self.grab)

    def grab(self, transition, point):
        """只采集当前合成输入的原生工具回执。"""
        actor = self.router.devices.index(point.device())
        action = transition.name
        self.events.append((actor, action))
        owners = self.passive if action.endswith("Passive") else self.exclusive
        if action.startswith("Grab"):
            owners.add(actor)
        else:
            owners.discard(actor)

    def sample(self):
        """原端应保留的连续状态。按住时记录原始按下位置，释放后不再把默认设备当作持有者。"""
        values = {name: prop.read() for name, prop in self.props.items()}
        device = values["centroid.device"]
        return dict(target=self.router.area.childItems().index(values["target"]),
                    active=values["active"], pointId=values["centroid.id"],
                    device=self.router.devices.index(device) if values["centroid.id"] >= 0 else None,
                    pos=values["centroid.scenePosition"].toTuple(),
                    press=values["centroid.scenePressPosition"].toTuple(),
                    delta=values["activeTranslation"].toTuple(),
                    accumulated=values["persistentTranslation"].toTuple())


def _image(window, positions):
    """仅取合成离屏帧。中心取色和独立生成的整幅期望画面分别验证。"""
    frame = window.grabWindow().convertToFormat(QImage.Format_RGB32)
    _check(not frame.isNull(), "未取得离屏画面")
    frame.setDevicePixelRatio(1)
    sx, sy = frame.width()/window.width(), frame.height()/window.height()
    expected = QImage(frame.size(), QImage.Format_RGB32)
    expected.fill(Qt.white)
    painter = QPainter(expected)
    centers = True
    try:
        painter.scale(sx, sy)
        for (x, y), color in zip(positions, (QColor("red"), QColor("blue")), strict=True):
            painter.fillRect(x, y, 80, 68, color)
            centers &= frame.pixelColor(round((x+40)*sx), round((y+34)*sy)) == color
    finally:
        painter.end()
    return centers, expected == frame


def _trial(component, devices, mode, offset, order, stamp, detail=False):
    """逐帧读回真实图形、画面、处理器状态和各设备抓取。时序、几何期望不交给切换层。"""
    window = component.create()
    _check(isinstance(window, QQuickWindow), "不能建立离屏画布")
    try:
        window.show()
        QGuiApplication.processEvents()
        router = _Switch(window, devices, mode)
        watch = _Watch(router)
        writable = {key: prop.isWritable() for key, prop in watch.props.items()}
        positions = list(_HOME)
        origins = [(120, 98), (495, 354) if offset else (520, 338)]
        ticks = [0, 0]
        passed = dict.fromkeys(_CHECKS, True)
        both = resumed = had_grab = False
        remaining = None
        trace = []
        for i, letter in enumerate(order):
            actor = int(letter == "b")
            step = ticks[actor]
            phase = _PHASE[step]
            delta = _DELTA[actor][step]
            point = _plus(origins[actor], delta)
            previous, cache = watch.sample(), _cache()
            watch.events.clear()
            if phase == "up" and ticks[1-actor] in (2, 3):
                # 另一端在此次松手前已经请求过移动，松手后至少还有一帧需要执行。
                remaining = 1-actor
                had_grab = remaining in watch.exclusive
            grab = router.send(actor, phase, point, stamp+i*30)
            state = watch.sample()
            ticks[actor] += 1
            positions[actor] = _plus(_HOME[actor], delta)
            actual = [item.position().toTuple() for item in router.area.childItems()]
            pressed = {d for d in (0, 1) if 0 < ticks[d] < 5}
            active = {d for d in pressed if ticks[d] > 1}
            both |= len(watch.exclusive) == 2
            resume = phase == "move" and actor == remaining
            resumed |= resume
            centers, pixels = _image(window, positions)
            checks = {
                "geometry": positions == actual,
                "centers": centers,
                "pixels": pixels,
                "capture": (watch.passive == pressed and watch.exclusive == active
                            and grab is (router.tool if actor in active else None)),
                "centroid": (phase == "up" or (state["device"] == actor and state["press"] == origins[actor]
                                               and state["pos"] == point)),
                # DragHandler 刚刚激活的那一帧 activeTranslation 为零，随后按初始按下点计算。
                "translation": phase != "move" or step < 2 or state["delta"] == delta,
                "primary": actor == 0 or 0 not in pressed or previous == state,
                "continuation": not resume or actual[actor] == positions[actor] and grab is router.tool,
                "cache": cache == _cache(),
            }
            for name, ok in checks.items():
                passed[name] &= ok
            if detail:
                trace.append(dict(actor=actor, phase=phase, point=point, expected=positions[:], actual=actual,
                                  state=state, events=watch.events[:], passive=sorted(watch.passive),
                                  exclusive=sorted(watch.exclusive), grabbed=grab is router.tool,
                                  failed=[name for name, ok in checks.items() if not ok]))
        QObject.disconnect(watch.link)
        _check(not watch.passive and not watch.exclusive, "松手后有未归还的原生捕获")
        return dict(order=order, passed=passed, both=both, resumed=resumed, hadGrab=had_grab,
                    trace=trace, writable=writable)
    finally:
        window.close()
        window.deleteLater()
        QGuiApplication.sendPostedEvents(window, QEvent.DeferredDelete)


def main():
    """同一套只含一个工具的未改造 QML 场景，逐组重建原生对象以免携带前一轮状态。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("仅允许独立离屏进程")
    app = QGuiApplication([])
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_SCENE, QUrl())
    _check(component.isReady(), component.errorString())
    devices = [QPointingDevice.primaryPointingDevice(),
               QPointingDevice("peer", 7289, QInputDevice.Mouse, QPointingDevice.Generic,
                               QInputDevice.Position, 1, 3, "peer", parent=app)]
    rows = []
    stamp = 10000
    untouched = _trial(component, devices, "unchanged", False, "aabbabbbaa", stamp, True)
    _check(not untouched["passed"]["geometry"] and not untouched["both"], "未切换目标的基线变化")
    _check({k for k, v in untouched["writable"].items() if v} == {"target", "persistentTranslation"},
           "可写的公开属性集合变化")
    stamp += 1000
    for mode, offset in product(_MODES, (False, True)):
        controls = []
        for order in ("aaaaabbbbb", "bbbbbaaaaa"):
            result = _trial(component, devices, mode, offset, order, stamp)
            _check(all(result["passed"].values()), f"串行对照不符 {mode} {offset} {result}")
            controls.append(order)
            stamp += 1000
        total = Counter()
        examples = []
        for order in _schedules():
            detail = order in ("aabbababba", "aabbabbbaa", "abababaabb")
            record = _trial(component, devices, mode, offset, order, stamp, detail)
            stamp += 1000
            counts = record["passed"]
            total.update({key: value for key, value in counts.items() if key != "continuation"})
            total["resumed"] += record["resumed"]
            total["hadGrab"] += record["hadGrab"]
            total["keptGrab"] += record["hadGrab"] and counts["continuation"]
            total["continued"] += record["resumed"] and counts["continuation"]
            total["orders"] += 1
            total["all"] += all(counts.values())
            total["both"] += record["both"]
            if detail:
                examples.append(record)
        _check(total["orders"] == 250 and total["capture"] == total["both"] == total["all"] == 0,
               "单处理器的原生抓取边界变化")
        _check(total["geometry"] == total["pixels"] == (0 if offset else 140),
               f"几何误差或画面结果变化 {dict(total)}")
        _check(total["resumed"] == 100 and total["continued"] == 0 and total["hadGrab"] == 32,
               f"同一设备的续拖表现变化 {dict(total)}")
        _check(total["cache"] == 250 and len(examples) == 3, "缺失样本或应用按键缓存异常")
        rows.append(dict(mode=mode, offset=offset, serial=controls, passed=dict(total), examples=examples))
    _check(not app.allWindows(), "离屏窗口未全部回收")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), scale=app.primaryScreen().devicePixelRatio(),
                          untouched=untouched, rows=rows)))


if __name__ == "__main__":
    main()
