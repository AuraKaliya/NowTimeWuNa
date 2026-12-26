"""单一离屏视口，两路选区、工具、预览和历史。检查数据、图元及真实渲染。"""
from contextlib import contextmanager
from dataclasses import asdict, replace
from itertools import product
import json

from PySide6.QtCore import QEvent, QPointF, Qt, qVersion
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtWidgets import QApplication

from .board import Board, Move, PEER, Pen, Sheet, USER
from .graphics_probe import _device, _offscreen, _TYPES


def _check(ok, detail):
    """关闭 Python 断言时仍要保留验收条件。"""
    if not ok:
        raise RuntimeError(detail)


class _Trial:
    """只按场景坐标向同一个视口发事件，动作计划和验收状态留在夹具中。"""

    def __init__(self, view):
        self.view, self.trace = view, []
        self.s, self.j = view.scene(), view.journal
        self.receipts = []
        self.s.selectionChanged.connect(self.selected)
        self.s.focusItemChanged.connect(self.focused)

    def selected(self):
        """观察是否发生先换后还。"""
        self.receipts.append("selection")

    def focused(self):
        """通过实际信号捕捉瞬时焦点变化。"""
        self.receipts.append("focus")

    def owner(self):
        """主端原生状态和场景图元的选中位分别读出。"""
        return (self.view.selected(USER), self.s.mouseGrabberItem(), self.s.focusItem(),
                frozenset(k for k, v in self.view.papers.items() if v.isSelected()),
                QApplication.focusWidget(), len(self.receipts))

    def event(self, owner, phase, point, ctrl=False):
        """按测试视口变换输入。"""
        view = self.view
        pos = view.mapFromScene(QPointF(*point))
        kind = _TYPES[phase][0] if phase in _TYPES else phase
        return QMouseEvent(kind, pos, view.viewport().mapToGlobal(pos),
                           Qt.NoButton if phase == "move" else Qt.LeftButton,
                           Qt.NoButton if phase == "up" else Qt.LeftButton,
                           Qt.ControlModifier if ctrl else Qt.NoModifier, view.devices[int(owner == PEER)])

    def send(self, owner, phase, point, *, ctrl=False, token=None, seq=0, accepted=True):
        """确认送入虚拟流的每一帧均未改动原生输入状态。"""
        event = self.event(owner, phase, point, ctrl)
        before = self.owner()
        if owner == PEER:
            if phase == "down" and self.view.tools[PEER] and token is None:
                token = self.view.prepare(owner, event)
            ok = self.view.send_peer(event, token, seq)
            _check(ok == accepted, (phase, point, seq, ok))
        else:
            QApplication.sendEvent(self.view.viewport(), event)
        QApplication.processEvents()
        if owner == PEER:
            _check(self.owner() == before, "虚拟输入改变主端选择、焦点或捕获")
        return token

    def choose(self, owner, keys):
        """通过普通点击及 Ctrl 点击形成真实单选、多选。"""
        self.view.use(owner, None)
        for i, key in enumerate(keys):
            for phase in ("down", "up"):
                self.send(owner, phase, self.point(key), ctrl=i > 0)
                if phase == "down" and owner == USER:
                    _check(self.s.mouseGrabberItem() is self.view.papers[key], "用户未取得原生抓取")
        _check(self.view.selected(owner) == set(keys), "选区错误")

    def point(self, key):
        """在当前已提交的图元内部取点。"""
        return (self.view.papers[key].sceneBoundingRect().topLeft() + QPointF(16, 20)).toTuple()

    def pixel(self, point):
        """在离屏视口上直接渲染并读色，包括未提交的前景装饰。"""
        vp = self.view.viewport()
        frame = QImage(vp.size(), QImage.Format_RGB32)
        frame.fill(Qt.transparent)
        vp.render(frame)
        return frame.pixelColor(self.view.mapFromScene(QPointF(*point))).name()

    def compare(self, expected, preview):
        """文档、预览和实际场景分别核实，半完成的组提交不能通过。"""
        _check(self.j.snapshot() == expected and self.j.snapshot(preview=True) == preview, "整组版本不符")
        for k, sheet in expected.items():
            paper = self.view.papers[k]
            _check(paper.state == sheet and paper.sceneBoundingRect().topLeft() == QPointF(sheet.x, sheet.y), "图元提前写入")

    def record(self, step):
        """回放只使用实际读回状态。"""
        index = self.view.selection.currentIndex()
        self.trace.append(dict(step=step, document={k: asdict(v) for k, v in self.j.snapshot().items()},
                               preview={k: asdict(v) for k, v in self.j.snapshot(preview=True).items()},
                               user=sorted(self.view.selected(USER)), peer=sorted(self.view.selected(PEER)),
                               focus=getattr(self.s.focusItem(), "key", None),
                               current=self.view.keys[index.row()] if index.isValid() else None,
                               grips=list(self.view.grips),
                               history={k: self.j.depth(k) for k in (USER, PEER)}))


@contextmanager
def _trial(mirror=False, scale=1):
    """替换对象标识、布局和视口坐标。实验工具不接收预期答案。"""
    names = ("图纸-四", "✨", "item 9", "α") if mirror else tuple("ABCD")
    xy = ((40, 24), (304, 24), (40, 156), (304, 156))
    sheets = {k: Sheet(*pos) for k, pos in zip(names, reversed(xy) if mirror else xy)}
    view = Board(sheets, (_device(0), _device(1)), (0, 0, 480, 280), (96, 76))
    view.resize(640, 390)
    view.scale(scale, scale)
    view.show()
    QApplication.processEvents()
    trial = _Trial(view)
    try:
        yield trial, names
    finally:
        view.close()
        view.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _dual(first, release, pens, mirror, scale, save):
    """交换两端的工具、先按与先松顺序。单笔包含两个移动帧，最终位置由输入独立推导。"""
    with _trial(mirror, scale) as (t, names):
        view = t.view
        actors = (USER, PEER)
        colors = ("#d64372", "#00897b")
        groups = [names[i:i+1] if pens[i] else names[i::2] for i in range(2)]
        expected = t.j.snapshot()
        working = expected.copy()
        initial = expected.copy()
        for i, owner in enumerate(actors):
            t.choose(owner, groups[i])
            view.use(owner, Pen(colors[i], 4 + i * 2) if pens[i] else Move((4, 10)[i]))
        def check_current():
            """无效索引的行号为负数，不能借用最后一个对象冒充成功。"""
            index = view.selection.currentIndex()
            _check(index.isValid() and index.model() is view._index and view.keys[index.row()] == groups[1][-1]
                   and view.scene().focusItem() is view.papers[groups[0][-1]], "当前对象错误")

        check_current()
        original = t.owner()
        if save:
            t.record("双方选好各自的对象")
        token = None
        live = set()
        points = [[], []]
        # 预期值按本夹具事先定义的位置计算，不从实际图元反推。
        for i, phase, step in ((first, "down", 0), (1-first, "down", 0), (0, "move", 1), (1, "move", 1),
                               (release, "move", 2), (release, "up", 2), (1-release, "move", 2),
                               (1-release, "up", 2)):
            owner = actors[i]
            start = initial[names[i]]
            local = (16 + (0 if i else 16*step), 20 + (16*step if i else 0))
            p = (start.x + local[0], start.y + local[1])
            grip = t.send(owner, phase, p, token=token if i else None, seq=3 if phase == "up" else step)
            if i:
                token = grip
            live.add(owner)
            if pens[i]:
                if phase != "up":
                    points[i].append(local)
                working[names[i]] = replace(start, lines=((colors[i], 4 + 2*i, tuple(points[i])),))
                _check(t.pixel((start.x+16, start.y+20)) == colors[i] and t.pixel(p) == colors[i],
                       "预览笔画或实际颜色不符")
            else:
                dx, dy = ((0, (0, 20, 30)[step]) if i else (16*step, 0))
                for k in groups[i]:
                    working[k] = replace(initial[k], x=initial[k].x + dx, y=initial[k].y + dy)
                if phase == "move":
                    sample = (start.x+48, start.y+76+dy) if i else (start.x+96+dx, start.y+36)
                    _check(t.pixel(sample) == ("#00897b" if i else "#3758d6"), "预览边框不符")
            if phase == "up":
                live.remove(owner)
                expected.update({key: working[key] for key in groups[i]})
            t.compare(expected, working)
            check_current()
            _check(set(view.grips) == live and t.owner() == original, "选区、设备捕获或焦点冲突")
            if save:
                label = "画笔" if pens[i] else "整组移动"
                action = {"down": "按下", "move": "预览", "up": "提交"}[phase]
                t.record(("乌娜" if i else "用户") + action + label)
        _check(all(t.j.depth(a) == (1, 0) for a in actors), "每次手势必须恰好提交一次")
        for redo in (False, True):
            for i in (release, 1-release):
                _check(view.replay(actors[i], redo=redo), "独立历史受阻")
                expected.update({k: (working if redo else initial)[k] for k in groups[i]})
                t.compare(expected, expected)
                _check(t.owner() == original and view.selected(PEER) == set(groups[1]), "回退修改选区")
                check_current()
                point = expected[names[i]]
                if pens[i]:
                    for x, y in ((16, 20), (16, 44) if i else (40, 20)):
                        _check(t.pixel((point.x+x, point.y+y)) == (colors[i] if redo else "#ffffff"), "笔画回退失效")
                else:
                    for key in groups[i]:
                        start = initial[key]
                        # 两端分别取仅在原位置和仅在新位置被图元覆盖的样点。
                        offsets = ((36, 12), (36, 88)) if i else ((12, 36), (108, 36))
                        pair = tuple(t.pixel((start.x+x, start.y+y)) for x, y in offsets)
                        expected_pair = ("#ffffff", "#d9dfef")
                        _check(pair == (expected_pair[::-1] if redo else expected_pair), ("移动回退失效", pair))
                if save:
                    t.record(("乌娜" if i else "用户") + ("重做" if redo else "撤销") + "自己的操作")
        return t.trace

def _interrupt(kind):
    """同一已发出的双成员手势遇到真实接管或前置条件变化，迟到释放不能写入。"""
    with _trial() as (t, _):
        view = t.view
        t.choose(USER, "A")
        t.choose(PEER, "BD")
        view.use(PEER, Move())
        p = t.point("B")
        end = (p[0]+32, p[1]+24)
        committed = t.j.snapshot()
        token = view.prepare(PEER, t.event(PEER, "down", p))
        _check(token is not None, "准备手势失败")
        if kind == "queued":
            t.choose(USER, "D")
            t.choose(USER, "A")
            t.send(PEER, "down", p, token=token, accepted=False)
        else:
            t.send(PEER, "down", p, token=token)
            t.send(PEER, "move", end, token=token, seq=1)
            _check(all(t.j.snapshot(preview=True)[k] != committed[k] for k in "BD"), "双对象预览缺失")
            if kind == "overlay":
                overlay = t.s.addRect(304, 156, 96, 76)
                overlay.setAcceptedMouseButtons(Qt.NoButton)
                overlay.setZValue(20)
                point = t.point("D")
                _check(view.itemAt(view.mapFromScene(QPointF(*point))) is overlay, "缺失前景覆盖物")
                t.send(USER, "down", point, ctrl=True)
                _check(t.s.mouseGrabberItem() is view.papers["D"] and PEER not in view.grips, "按下时未接管")
                t.send(USER, "up", point, ctrl=True)
            elif kind == "grab":
                item = view.papers["D"]
                item.grabMouse()
                _check(t.s.mouseGrabberItem() is item and PEER not in view.grips, "真实捕获未接管")
                item.ungrabMouse()
            elif kind == "transient":
                view.papers["D"].setSelected(True)
                view.papers["D"].setSelected(False)
            elif kind == "replace":
                view.replace({"D": committed["D"]})
            elif kind == "reset":
                view._index.clear()
            elif kind == "model":
                from PySide6.QtGui import QStandardItemModel
                view.selection.setModel(QStandardItemModel(4, 1, view))
            elif kind == "reselect":
                view.selection.clear()
            elif kind == "detached":
                t.s.removeItem(view.papers["D"])
            elif kind == "transform":
                view.papers["D"].setRotation(15)
            elif kind == "params":
                view.use(PEER, Move(8))
            elif kind == "cancel":
                view.cancel(PEER)
            elif kind == "camera":
                view.scale(1.1, 1.1)
            elif kind == "hidden":
                view.hide()
                view.show()
            elif kind == "order":
                t.send(PEER, "move", end, token=token, seq=3, accepted=False)
            else:
                raise ValueError(kind)
        t.send(PEER, "up", end, token=token, seq=2, accepted=False)
        if kind == "transform":
            view.papers["D"].setRotation(0)
        t.compare(committed, committed)
        _check(not view.grips and t.j.depth(PEER) == (0, 0), "旧手势未清理")
        if kind in ("model", "reset"):
            _check(not view._ready and not view.selected(PEER), "索引重建后仍绑定旧行号")


def _takeover():
    """用户完成一笔后接管乌娜组内单个对象，整组预览消失，用户历史和结果独立。"""
    with _trial() as (t, _):
        v = t.view
        t.choose(USER, "A")
        t.choose(PEER, "BD")
        v.use(USER, Pen("#d64372", 5))
        v.use(PEER, Move())
        t.record("用户选 A，乌娜选 B 和 D")
        t.send(USER, "down", t.point("A"))
        t.send(USER, "move", (92, 76))
        token = t.send(PEER, "down", t.point("B"))
        t.send(PEER, "move", (352, 68), token=token, seq=1)
        t.record("用户绘画，乌娜预览整组移动")
        t.send(USER, "up", (116, 76))
        t.record("用户提交笔画，乌娜仍在拖动")
        committed = t.j.snapshot()
        _check(t.j.depth(USER) == (1, 0) and t.j.snapshot(preview=True)["D"] != committed["D"], "重叠缺失")
        t.choose(USER, "D")
        t.record("用户接管 D，两个对象的预览一起取消")
        t.send(PEER, "up", (352, 68), token=token, seq=2, accepted=False)
        _check(v.prepare(PEER, t.event(PEER, "down", t.point("B"))) is None, "冲突成员错误放行")
        t.compare(committed, committed)
        v.use(USER, Move())
        t.send(USER, "down", t.point("D"))
        t.send(USER, "move", (280, 176))
        t.send(USER, "up", (280, 176))
        after = committed | {"D": replace(committed["D"], x=264)}
        t.compare(after, after)
        _check(t.j.depth(USER) == (2, 0) and t.j.depth(PEER) == (0, 0) and not v.replay(PEER), "撤销串扰")
        t.record("用户继续移动 D，已有笔画保留")
        _check(v.replay(USER), "原端撤销失败")
        t.compare(committed, committed)
        _check(t.pixel((92, 76)) == "#d64372", "无关笔画丢失")
        t.record("用户仅撤销自己的移动")
        return t.trace


def _edges():
    """栈顶含用户已抓取但未选中的成员时拒绝重放。验证切换工具不会吞掉原生释放。"""
    with _trial() as (t, _):
        v = t.view
        t.choose(USER, "A")
        t.choose(PEER, "BD")
        v.use(PEER, Move())
        p = t.point("B")
        first = t.send(PEER, "down", p)
        v.cancel(PEER)
        second = t.send(PEER, "down", p)
        end = (p[0]+12, p[1])
        t.send(PEER, "up", end, token=first, seq=1, accepted=False)
        t.send(PEER, "up", end, token=second, seq=1)
        _check(t.j.snapshot()["D"].x == 316 and t.j.depth(PEER) == (1, 0), "新手势错误")
        t.send(PEER, QEvent.MouseButtonDblClick, p, accepted=False)
        before = t.owner()
        QApplication.sendEvent(v.viewport(), t.event(PEER, QEvent.MouseButtonDblClick, p))
        _check(t.owner() == before, "未支持的第二路事件进入原生视口")
        for redo in (False, True):
            p = t.point("D")
            t.send(USER, "down", p, ctrl=True)
            _check(t.s.mouseGrabberItem() is v.papers["D"] and "D" not in v.selected(USER), "抓取反例无效")
            state, depth = t.j.snapshot(), t.j.depth(PEER)
            _check(not v.replay(PEER, redo=redo) and t.j.depth(PEER) == depth, "抓取中历史被改写")
            t.compare(state, state)
            v.use(USER, Move())
            t.send(USER, "up", p, ctrl=True)
            _check(t.s.mouseGrabberItem() is None, "换工具吞掉原生释放")
            t.choose(USER, "C")
            _check(v.replay(PEER, redo=redo), "交还后无法合法重放")
        # 不相交时，用户原生捕获仍在，全程允许第二路完成另一对象的笔画。
        t.choose(PEER, "B")
        v.use(PEER, Pen("#00897b", 4))
        p = t.point("A")
        t.send(USER, "down", p)
        _check(t.s.mouseGrabberItem() is v.papers["A"], "原生按下失效")
        x, y = t.point("B")
        grip = t.send(PEER, "down", (x, y))
        t.send(PEER, "move", (x+20, y), token=grip, seq=1)
        t.send(PEER, "up", (x+24, y), token=grip, seq=2)
        _check(t.s.mouseGrabberItem() is v.papers["A"] and t.pixel((x+20, y)) == "#00897b", "无关目标串扰")
        t.send(USER, "up", p)
        _check(t.s.mouseGrabberItem() is None and v.selected(USER) == {"A"}, "原生选择未完成")


def _publication():
    """同步几何回调和发布信号都必须看到完整的旧组或新组，同时复核真实场景索引。"""
    from unittest.mock import patch
    from . import board

    samples, observed, active = [], [], False
    watching = False

    def read():
        """从场景几何读出两项，不从目标文档推断画面。"""
        return tuple(t.view.papers[k].sceneBoundingRect().left() for k in "BD")

    class Witness(board._Paper):
        """在 Qt 的同步几何查询及位置变更入口观察两项，避免漏掉先写后补。"""

        def observe(self):
            """读数本身可能触发几何查询，只记录最外层。"""
            nonlocal active
            if watching and not active:
                active = True
                try:
                    samples.append(read())
                finally:
                    active = False

        def boundingRect(self):
            """Qt 查找、绘制和索引都会到达此处。"""
            self.observe()
            return super().boundingRect()

        def itemChange(self, kind, value):
            """若退回逐成员改坐标，必须能检出第一项已经生效的时间窗。"""
            if kind == board.QGraphicsItem.ItemPositionHasChanged:
                self.observe()
            return super().itemChange(kind, value)

    with patch.object(board, "_Paper", Witness), _trial() as (t, _):
        v = t.view
        for k in "BD":
            v.papers[k].setFlag(board.QGraphicsItem.ItemSendsGeometryChanges)
        t.choose(USER, "AC")
        t.choose(PEER, "BD")
        v.use(PEER, Move())

        def publish():
            """在真实同步通知内核验文档、图元和命中。"""
            keys = (v.itemAt(v.mapFromScene(QPointF(412, y))) for y in (44, 176))
            observed.append((tuple(t.j.snapshot()[k].x for k in "BD"), read(),
                             tuple(getattr(item, "key", None) for item in keys)))

        v.published.connect(publish)
        watching = True
        token = t.send(PEER, "down", t.point("B"))
        t.send(PEER, "move", (352, 44), token=token, seq=1)
        _check(not observed and read() == (304, 304), "预览污染真实场景")
        t.send(PEER, "up", (352, 44), token=token, seq=2)
        _check(v.replay(PEER) and v.replay(PEER, redo=True), "整组回退失败")
        QApplication.processEvents()
        watching = False
        old, new = (304, 304), (336, 336)
        _check(set(samples) == {old, new}, ("同步回调读到部分更新", set(samples)))
        _check(observed == [(new, new, ("B", "D")), (old, old, (None, None)), (new, new, ("B", "D"))],
               ("整组发布或索引异常", observed))
    return {"publications": len(observed), "mixed": sum(a != b for a, b in samples),
            "geometry_checks": len(samples)}


def probe():
    """保留代表轨迹。每类改变来源顺序、布局、视口倍率、两种工具组合。"""
    app = _offscreen()
    app.setQuitOnLastWindowClosed(False)
    examples, matrix = {}, {}
    for pens, title in (((False, False), "双选区移动"), ((True, True), "两支画笔"),
                        ((True, False), "画笔与移动"), ((False, True), "移动与画笔")):
        count = 0
        for first, release, mirror, zoom in product((0, 1), (0, 1), (False, True), (1, 1.25)):
            trace = _dual(first, release, pens, mirror, zoom, count == 0)
            if trace:
                examples[title] = trace
            count += 1
        matrix[title] = count
    examples["用户接管"] = _takeover()
    kinds = ("queued", "overlay", "grab", "transient", "replace", "reset", "model",
             "reselect", "params", "cancel", "camera", "hidden", "order", "detached", "transform")
    for kind in kinds:
        try:
            _interrupt(kind)
        except Exception as exc:
            raise RuntimeError(kind) from exc
    _edges()
    publication = _publication()
    return dict(publication=publication, qt=qVersion(), platform=app.platformName(), scale=app.devicePixelRatio(), matrix=matrix,
                conflicts=kinds, takeover=True, native_release=True, history_grab=True, examples=examples)


if __name__ == "__main__":
    print(json.dumps(probe()))
