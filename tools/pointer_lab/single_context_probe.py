"""用专用离屏原生鼠标驱动单槽 QML 工具。原宿主只认识一个鼠标和一份工具状态。"""

from collections import Counter
from contextlib import contextmanager
import json
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QUrl, qVersion
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

from .position_store import workspace
from .single_context import MouseDispatch, SingleContext
from .vector_probe import _schedules


# 单一工具的两种实现，均无第二路、保存或切换上下文的代码。只读写本工具的标量状态。
_TOOLS = {
    "free": """
        property bool held: false
        property point origin: Qt.point(0,0)
        property point last: Qt.point(0,0)
        function step(phase: int, p: point): point {
            if ((phase === 0) === held) return Qt.point(NaN,NaN)
            if (phase === 0) origin = p
            held = phase !== 2
            last = p
            return Qt.point(p.x-origin.x, p.y-origin.y)
        }""",
    "grid": """
        property int samples: 0
        property point previous: Qt.point(0,0)
        property double dx: 0
        property double dy: 0
        function step(phase: int, p: point): point {
            if ((phase === 0) !== (samples === 0)) return Qt.point(NaN,NaN)
            dx = phase === 0 ? 0 : dx + p.x-previous.x
            dy = phase === 0 ? 0 : dy + p.y-previous.y
            previous = p
            samples = phase === 2 ? 0 : samples+1
            return Qt.point(8*Math.round(dx/8), 8*Math.round(dy/8))
        }""",
}
_QML = """import QtQuick
Window {
    width: 640; height: 400; color: "white"
    signal stroke(int phase, QtObject item, point position)
    id: root
    QtObject { id: tool
        TOOL
    }
    Item {
        id: layer; anchors.fill: parent
        Rectangle { x: 64; y: 72; width: 72; height: 64; color: "#a63b51" }
        Rectangle { x: 456; y: 252; width: 88; height: 72; color: "#2d6497" }
        Rectangle { x: 284; y: 192; width: 64; height: 60; color: "#238456" }
    }
    MouseArea {
        anchors.fill: parent
        property Item picked: null
        property point initial
        function sample(phase: int, x: real, y: real) {
            if (!picked) return
            let delta = tool.step(phase, Qt.point(x,y))
            root.stroke(phase, picked, Qt.point(initial.x+delta.x, initial.y+delta.y))
            if (phase === 2) picked = null
        }
        onPressed: e => {
            picked = layer.childAt(e.x,e.y)
            if (picked) initial = Qt.point(picked.x,picked.y)
            sample(0,e.x,e.y)
        }
        onPositionChanged: e => { if (pressed) sample(1,e.x,e.y) }
        onReleased: e => sample(2,e.x,e.y)
    }
}"""

_PHASE = (0, 1, 1, 1, 2)
_ORIGINS = ((64, 72), (456, 252), (284, 192))
_ANCHOR = ((80, 100), (508, 268))
_DELTA = (((0, 0), (36, 20), (112, -24), (160, 36), (160, 36)),
          ((0, 0), (-36, -16), (-116, 28), (-156, -52), (-156, -52)))


def _check(value, why):
    """核验不得因 Python 优化级别而关闭。"""
    if not value:
        raise RuntimeError(str(why))


def _template(engine, name):
    """只装载本文件固定的合成宿主。"""
    component = QQmlComponent(engine)
    component.setData(_QML.replace("TOOL", _TOOLS[name]).encode(), QUrl())
    _check(component.isReady(), component.errorString())
    return component


class Host(QObject):
    """普通单鼠标宿主的作品绑定。仅原鼠标拖动提供画面预览，作品只在原生松开时提交。"""

    def __init__(self, window, owner):
        super().__init__()
        self.window, self.owner = window, owner
        layer, self.area = window.contentItem().childItems()
        self.nodes = layer.childItems()
        self.style = [(int(i.width()), int(i.height()), i.property("color")) for i in self.nodes]
        self.mouse, self.history, self.changes = [], [], []
        self.rejected = False
        self.tool, = [o for o in window.findChildren(QObject) if hasattr(o, "step")]
        meta = self.tool.metaObject()
        self.fields = [meta.property(i) for i in range(meta.propertyOffset(), meta.propertyCount())]
        for field in self.fields:
            getattr(self.tool, field.name()+"Changed").connect(self.notified)
        window.stroke.connect(self.stroke)
        self.ticket = None
        self.area.installEventFilter(self)

    def notified(self):
        """核对用户在单独操作和两路交错时得到的工具通知。"""
        self.changes.append(self.state())

    def state(self):
        """只读工具实例自身公开值，与切换器分开取样。"""
        result = []
        for field in self.fields:
            v = field.read(self.tool)
            result.append(v.toTuple() if isinstance(v, QPointF) else v)
        return result

    def eventFilter(self, obj, event):
        """观察原生鼠标接收端，未处理的悬停不计入手势。"""
        kinds = (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease)
        if event.type() in kinds and (event.type() != QEvent.MouseMove or event.buttons()):
            self.mouse.append((kinds.index(event.type()), event.position().toTuple(),
                               event.buttons().value, event.modifiers().value, event.source().name))
        return False

    def stroke(self, phase, item, pos):
        """原端只消费工具返回的实际坐标。"""
        index = self.nodes.index(item)
        if phase == 0:
            self.ticket = self.owner.prepare(index)
            self.rejected = self.owner.snapshot()[index] != item.position().toTuple()
            if self.rejected:
                self.owner.cancel(self.ticket)
                self.ticket = None
        if self.rejected:
            if phase == 2:
                item.setPosition(QPointF(*self.owner.snapshot()[index]))
            return
        _check(self.owner.preview(self.ticket, *pos.toTuple()), "主端更新失败")
        item.setPosition(pos)
        self.history.append((phase, index, pos.toTuple()))
        if phase == 2:
            _check(self.owner.commit(self.ticket) in ("committed", "unchanged"), "主端提交失败")
            self.ticket = None

    def refresh(self, idx):
        """发布后由宿主读回位置，不能从第二路的预测坐标直接刷新。"""
        _check(self.area.property("picked") is not self.nodes[idx], "不可覆盖主端拖动")
        self.nodes[idx].setPosition(QPointF(*self.owner.snapshot()[idx]))

    def primary(self, phase, p):
        """只经测试进程唯一离屏 QWindow 注入，接收端必须走原鼠标路径。"""
        if phase == 1:
            QTest.mouseMove(self.window, p)
        else:
            action = QTest.mousePress if phase == 0 else QTest.mouseRelease
            action(self.window, Qt.LeftButton, Qt.NoModifier, p)
        QGuiApplication.processEvents()

    def receipt(self):
        """保留主端事件、工具信号、笔画、原生抓取和状态轨迹。"""
        return (self.mouse[:], self.changes[:], self.history[:], self.state(),
                self.window.mouseGrabberItem() is self.area, QGuiApplication.mouseButtons().value)


@contextmanager
def _scene(template, ports, enabled=True):
    """同时只允许一个窗口，工具不可重建，第二路随手势取消而清理。"""
    app = QGuiApplication.instance()
    _check(not app.allWindows() and not app.mouseButtons(), "前一个宿主未回收")
    window = template.create()
    _check(isinstance(window, QQuickWindow), "宿主创建失败")
    window.show()
    app.processEvents()
    try:
        host = Host(window, ports[0])
        ctx = SingleContext(window, ports[1], host.refresh, value_only=True) if enabled else None
        try:
            yield host, ctx
        finally:
            if ctx:
                ctx.close()
    finally:
        window.close()
        window.deleteLater()
        app.sendPostedEvents(window, QEvent.DeferredDelete)

def _point(index, tick):
    """原鼠标与第二路分别从对象内的不同偏心位置开始。"""
    return QPoint(*_ANCHOR[index]) + QPoint(*_DELTA[index][tick])


def _solo(template, ports, idx):
    """不用任何切换器，独立记录主鼠标直接使用工具时的基准。"""
    with _scene(template, ports, False) as (h, _):
        results = [h.receipt()]
        for n, phase in enumerate(_PHASE):
            h.primary(phase, _point(idx, n))
            results.append(h.receipt())
        _check(len(h.mouse) == len(h.history) == 5 and len(h.changes) > 3, "原端基线丢帧")
        _check(h.history[-1][2] != _ORIGINS[idx] and ports[1].snapshot()[idx] == h.history[-1][2],
               "单笔基准没有落到作品")
        _check(ports[0].undo_last() == "committed" and ports[1].snapshot() == _ORIGINS, "基准无法清理")
        return results


def _image(host, positions):
    """从独立位置重绘整帧，任何临时借用都不能留下第二路的未提交预览。"""
    image = host.window.grabWindow()
    dpr = host.window.devicePixelRatio()
    _check(not image.isNull() and image.size() == host.window.size()*dpr, "窗口帧尺寸异常")
    reference = QImage(image.size(), image.format())
    reference.fill(Qt.white)
    with QPainter(reference) as painter:
        painter.scale(dpr, dpr)
        for pos, (width, height, color) in zip(positions, host.style, strict=True):
            painter.fillRect(int(pos[0]), int(pos[1]), width, height, color)
    _check(image == reference, "画面与独立预期不一致")


def _trial(template, ports, solo, order, flip, publish, record):
    """每帧比较工具和单路基准。两路同时有未完成的操作，先结束哪一端均可。"""
    primary, second = flip, 1-flip
    owner, peer = ports
    counts, trace = [0, 0], []
    before, versions = owner.state()
    _check(before == _ORIGINS, "存在上一笔残留")
    expected, visible, revision = list(before), list(before), list(versions)
    ticket = None
    with _scene(template, ports) as (h, ctx):
        for who in order:
            i = primary if who == "a" else second
            n = counts[i]
            phase = _PHASE[n]
            point = _point(i, n)
            target = solo[i][n+1][2][-1][2]
            if who == "a":
                h.primary(phase, point)
                visible[i] = target
            elif phase == 0:
                ticket = ctx.begin(QPointF(point))
                _check(ticket is not None, "第二路无法开始")
            elif phase == 1:
                _check(ctx.move(ticket, QPointF(point)), "第二路移动失败")
            elif publish:
                _check(ctx.finish(ticket, QPointF(point)) == "committed", "未能独立提交")
                visible[i] = target
            else:
                _check(ctx.cancel(ticket), "未能独立取消")
            counts[i] += 1
            if phase == 2 and (who == "a" or publish):
                expected[i] = target
                revision[i] += 1
            if 0 < counts[second] < 5:
                private = solo[second][counts[second]][2][-1][2]
                _check(ctx.preview == (second, private), ("草稿与原工具语义不同", order, ctx.preview, private))
            else:
                _check(ctx.preview is None, "残留草稿")
            _check(h.receipt() == solo[primary][counts[primary]], ("主端偏离基线", order, counts, h.receipt()))
            _check(not ctx.unknown and tuple(x.position().toTuple() for x in h.nodes) == tuple(visible)
                   and owner.state() == peer.state() == (tuple(expected), tuple(revision)),
                   ("作品提前生效或覆盖他人", order, counts, expected, visible, owner.state()))
            _image(h, visible)
            if record:
                trace.append(dict(source=who, phase=phase, point=point.toTuple(), draft=ctx.preview,
                                  shown=visible[:], work=expected[:], version=revision[:], tool=h.state(),
                                  received=len(h.mouse), grabbed=h.window.mouseGrabberItem() is h.area))
        _check(not ctx.move(ticket, QPointF(44, 48)) and not ctx.cancel(ticket), "旧手势仍可用")
        _check(ctx.undo_last() == ("committed" if publish else "blocked"), "独立逆操作失败")
        if publish:
            revision[second] += 1
        expected[second] = before[second]
        _check(owner.state() == (tuple(expected), tuple(revision)) and ctx.undo_last() == "blocked",
               "误回退原端或重复撤回")
        _image(h, expected)
        after = owner.snapshot()
        _check(owner.undo_last() == "committed" and peer.snapshot() == before, "原端单独撤回失败")
        return dict(order=order, primary=primary, publish=publish, trace=trace, afterPeerUndo=after,
                    afterBothUndo=peer.snapshot())


def _run(template, ports):
    """两套单路基准，各用不同对象核验。每项都交替执行提交和取消。"""
    solo = [_solo(template, ports, i) for i in (0, 1)]
    totals, examples = Counter(), []
    for n, order in enumerate(_schedules()):
        for publish in (False, True):
            flip = n % 2
            sample = order in ("abababbbaa", "abababaabb", "bababaabba", "babababbaa")
            row = _trial(template, ports, solo, order, flip, publish, sample)
            if sample:
                examples.append(row)
            totals["orders"] += 1
            totals["commit" if publish else "cancel"] += 1
            if order.endswith("a") and publish:
                totals["undo_after_later_user"] += 1
    return dict(stats=dict(totals), samples=examples, solo=solo)

def _guards(template):
    """在主端仍持有原生抓取时接管、撤回和取消。单独检查写锁与提交后失联。"""
    outcomes = {}
    for case in ("takeover", "stale", "modifier", "release", "aba", "owner_undo", "peer_undo",
                 "reentry", "silent", "layer", "store", "after_commit", "interlock", "reuse", "rotation", "muted", "stale_view"):
        with workspace(_ORIGINS) as ports, _scene(template, ports) as (host, ctx):
            owner, peer = ports
            p, q, r = (_point(1, n) for n in range(3))
            a, b = _point(0, 0), _point(0, 1)
            t = ctx.begin(QPointF(p))
            _check(ctx.move(t, QPointF(q)), "第二路未开始")
            status = "blocked"
            if case == "takeover":
                host.primary(0, p)
                _check(not ctx.preview and not ctx.move(t, QPointF(r)), "用户已接管")
                host.primary(1, r)
                host.primary(2, r)
                _check(ctx.finish(t, QPointF(q)) == "blocked" and owner.versions() == (0, 1, 0)
                       and owner.snapshot()[1] == host.history[-1][2], "覆盖接管")
            elif case == "stale":
                _check(ctx.cancel(t), "不能取消")
                new = ctx.begin(QPointF(p))
                _check(not ctx.cancel(t) and ctx.finish(t, QPointF(r)) == "blocked" and ctx.cancel(new),
                       "旧凭据影响新操作")
            elif case == "modifier":
                mods = Qt.ShiftModifier | Qt.ControlModifier
                QTest.mousePress(host.window, Qt.LeftButton, mods, a)
                _check(ctx.move(t, QPointF(r)) and QGuiApplication.keyboardModifiers() == mods
                       and host.mouse[-1][3] == mods.value, "修饰键被改写")
                _check(ctx.cancel(t), "不能取消")
                host.primary(1, b)
                host.primary(2, b)
                status = "cancelled"
            elif case == "release":
                host.primary(0, a)
                host.primary(1, b)
                _check(ctx.cancel(t) and ctx.begin(QPointF(b)) is None, "主端对象被抢占")
                host.primary(2, b)
            elif case == "aba":
                # 同一图元改动后回到原位。仅有版本能够分辨。
                for target in ((456, 228), _ORIGINS[1]):
                    other = owner.prepare(1)
                    _check(owner.preview(other, *target) and owner.commit(other) == "committed", "外部变更失败")
                status = ctx.finish(t, QPointF(r))
                _check(status == "conflict" and owner.versions() == (0, 2, 0), "同值不同版本误提交")
            elif case in ("peer_undo", "owner_undo"):
                _check(ctx.finish(t, QPointF(q)) == "committed", "独立撤回准备失败")
                # 主端可能在第二路提交后按中同一图元。当前手势未结束时不得回退它。
                start = q if case == "peer_undo" else a
                end = start + QPoint(48, 24)
                host.primary(0, start)
                host.primary(1, end)
                if case == "peer_undo":
                    _check(ctx.undo_last() == "blocked", "用户接管时仍撤回")
                else:
                    _check(owner.undo_last() == "blocked", "原端未结束却可直接撤销")
                host.primary(2, end)
                if case == "peer_undo":
                    status = ctx.undo_last()
                    _check(status == "conflict" and owner.snapshot()[1] == host.history[-1][2], "覆盖后续写入")
                else:
                    status = owner.undo_last()
                    host.refresh(0)
                    _check(status == "committed" and peer.snapshot()[0] == _ORIGINS[0]
                           and peer.snapshot()[1] != _ORIGINS[1], "主端撤回影响第二路")
            elif case == "reentry":
                nested = []
                host.window.stroke.connect(lambda *_: nested.append(ctx.finish(t, QPointF(r))))
                host.primary(0, a)
                host.primary(1, b)
                host.primary(2, b)
                _check(nested == ["blocked"]*3 and owner.versions() == (1, 0, 0), "从主端栈嵌入")
            elif case in ("silent", "layer"):
                item = host.nodes[1]
                if case == "silent":
                    item.blockSignals(True)
                else:
                    item.parentItem().setScale(.75)
                    item.parentItem().setScale(1)
                _check(ctx.finish(t, QPointF(q)) == "blocked", "现场失效")
                item.blockSignals(False)
            elif case == "reuse":
                _check(ctx.finish(t, QPointF(q)) == "committed", "首笔未提交")
                other = peer.prepare(0)
                _check(peer.preview(other, 66, 77) and peer.commit(other) == "committed", "同端复用失败")
                host.refresh(0)
                host.primary(0, a)
                _check(ctx.undo_last() == "blocked" and peer.snapshot()[0] == (66, 77), "撤回了错误的对象")
                host.primary(2, a)
                _check(peer.undo_last(expected=other) == "committed", "误消费其它笔的撤回资格")
                host.refresh(0)
            elif case == "rotation":
                host.nodes[1].setRotation(35)
                host.nodes[1].setRotation(0)
                _check(ctx.finish(t, QPointF(r)) == "blocked", "临时变换未失效")
            elif case == "muted":
                host.area.blockSignals(True)
                host.primary(0, p)
                host.primary(2, p)
                host.area.blockSignals(False)
                _check(ctx.finish(t, QPointF(r)) == "blocked", "没有接收证据仍可提交")
            elif case == "stale_view":
                _check(ctx.cancel(t), "准备失败")
                other = peer.prepare(1)
                _check(peer.preview(other, 400, 206) and peer.commit(other) == "committed", "准备旧画面失败")
                host.primary(0, p)
                host.primary(2, p)
                _check(host.rejected and host.nodes[1].position().toTuple() == owner.snapshot()[1] == (400, 206)
                       and owner.versions() == (0, 1, 0), "旧画面覆盖了新提交")
            elif case == "store":
                # 同步联动在 SQLite 写事务内部。接入器必须在公开结果前拒绝并完整回滚。
                peer._db.execute("CREATE TRIGGER linked AFTER UPDATE OF x ON nodes WHEN NEW.id=1 "
                                 "BEGIN UPDATE nodes SET y=y+9 WHERE id=2; END")
                host.primary(0, a)
                host.primary(1, b)
                status = ctx.finish(t, QPointF(q))
                _check(status == "rolled_back" and owner.state() == (_ORIGINS, (0, 0, 0)), "存储联动泄露")
                host.primary(2, b)
                _check(peer.versions() == (1, 0, 0), "影响主端提交")
            elif case == "after_commit":
                # 视图联动在数据库提交之后，数据库回滚无法覆盖这类宿主回调。
                host.nodes[1].xChanged.connect(lambda: host.nodes[2].setProperty("color", "blue"))
                status = ctx.finish(t, QPointF(q))
                _check(status == "committed_unverified" and ctx.unknown and owner.versions() == (0, 1, 0)
                       and host.nodes[2].property("color") != host.style[2][2]
                       and ctx.finish(t, QPointF(q)) == "blocked", "误报成功或重复发布")
            else:
                owner._db.execute("BEGIN IMMEDIATE")
                try:
                    status = ctx.finish(t, QPointF(q))
                    _check(status == "busy" and ctx.finish(t, QPointF(q)) == "blocked", "忙时自动追发")
                finally:
                    owner._db.rollback()
            _check(not ctx.preview and not ctx.cancel(t) and peer.state() == owner.state(), "退出有残留")
            outcomes[case] = dict(status=status, versions=owner.versions(), positions=owner.snapshot(),
                                  unknown=ctx.unknown, mouse=host.mouse)
    return outcomes


def _admission(template):
    """公开结构不代表授权。对不一致的坐标空间、重复接入和已有鼠标按下逐项拒绝。"""
    rejected = []
    with workspace(_ORIGINS) as ports, _scene(template, ports, False) as (h, _):
        layer = h.nodes[0].parentItem()
        for mode in ("undeclared", "scaled", "active", "duplicate"):
            if mode == "scaled":
                layer.setScale(.75)
            if mode == "active":
                h.primary(0, _point(0, 0))
            if mode == "duplicate":
                active = SingleContext(h.window, ports[1], h.refresh, value_only=True)
            try:
                SingleContext(h.window, ports[1], h.refresh, value_only=mode != "undeclared")
            except ValueError:
                rejected.append(mode)
            finally:
                layer.setScale(1)
                if mode == "active":
                    h.primary(2, _point(0, 0))
                if mode == "duplicate":
                    active.close()
        _check(len(rejected) == 4 and ports[0].snapshot() == _ORIGINS, "错误接入")
    return rejected


def main():
    """独立进程，不允许平台回退。只用工程下的临时合成作品。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                    QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("需要专用离屏进程")
    app = MouseDispatch([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen", "禁止真实窗口")
    eng = QQmlEngine()
    results = {}
    for name in _TOOLS:
        template = _template(eng, name)
        guards = _guards(template)
        with workspace(_ORIGINS) as ports:
            results[name] = dict(**_run(template, ports), guards=guards, rejected=_admission(template))
    _check(not app.allWindows() and not app.mouseButtons(), "离屏实验有残留")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          results=results), allow_nan=False))


if __name__ == "__main__":
    main()
