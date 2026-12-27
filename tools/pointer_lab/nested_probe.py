"""非交互式多作品验收。由启动方启用发现，其余只提供窗口坐标和当次能力凭据。"""

from itertools import product
import json
import os

from PySide6.QtCore import QEvent, QPointF, Qt, qVersion
from PySide6.QtGui import QGuiApplication, QUndoCommand, QUndoStack
from PySide6.QtQuick import QQuickItem
from shiboken6 import isValid

from .canvas_discovery import CanvasRegistry
from .nested_fixture import spread
from .quick_probe import _cache
from .vector_fixture import _require
from .vector_probe import _owner, _PHASES, _plus, _schedules


_DELTAS = (((0, 0), (16, -9), (12, 17), (21, 10), (21, 10)),
           ((0, 0), (-16, 12), (-19, -8), (-13, -14), (-13, -14)))


def _anchor(doc, index):
    """用声明布局与独立旋转公式给出窗口坐标，不把对象传入接入层。"""
    return tuple(map(round, doc.project(doc.original[index])))


def _lease(registry, anchor):
    """只允许最新观察的单次绑定。"""
    info = registry.inspect()
    _require(info and info[1:] == (2, 4), "没有从原始窗口发现双作品及现有工具")
    c = registry.bind(info[0], anchor)
    _require(c is not None and registry.bind(info[0], anchor) is None, "错绑或重复使用观察")
    return c


def _image(w):
    """只取自建画布的离屏软件帧。"""
    image = w.grabWindow()
    _require(not image.isNull() and image.width() == round(w.width()*w.devicePixelRatio()), "离屏图像不完整")
    return image


def _trial(registry, kind, layout, side, order, reverse, *, record=False):
    """逐笔比对实际路径、端点、原栈与非活动作品。历史顺序只取决于两端何时松手。"""
    with spread(kind, layout % 2, layout, side) as (w, group, docs):
        doc, other = docs[side], docs[1-side]
        nodes = (2, 1) if reverse else (1, 2)
        anchors = [_anchor(doc, i) for i in nodes]
        prior = QUndoCommand("原始编辑")
        doc.stack.push(prior)
        doc.stack.setClean()
        c = _lease(registry, anchors[1])
        _require(c.history.stack is doc.stack and c.window is w, "未绑定对应的原生作品")
        f = c.flow
        expected = list(doc.original)
        frames, committed = [], [list(expected)]
        tick = [0, 0]
        simultaneous = False
        initial = _image(w)
        split = initial.width()//2
        protected = initial.copy((1-side)*split, 0, split, initial.height())

        def sample(action, point=()):
            """逐帧校验，两份作品即使内容完全相同也分别核对。"""
            image = _image(w) if record else None
            path = doc.check(expected, image)
            untouched = other.check(other.original, image)
            _require(group.activeStack() is doc.stack and other.stack.isClean() and not other.stack.count()
                     and doc.stack.command(0) is prior, "其它作品或原历史受损")
            if record:
                _require(protected == image.copy((1-side)*split, 0, split, image.height()), "另一作品像素改变")
                frames.append(dict(action=action, point=point, path=path, other=untouched,
                                   step=doc.stack.index()-1, clean=doc.stack.isClean()))
            return path

        original = previous = sample("start")
        for label in order:
            src = int(label == "b")
            n = tick[src]
            node, phase = nodes[src], _PHASES[n]
            delta = _DELTAS[src][n]
            point = _plus(anchors[src], delta)
            if src:
                before = _cache()
                if n:
                    f.advance(f.ticket, point, release=n == 4)
                else:
                    f.press(point)
                _require(before == _cache() and f.status == ("complete" if n == 4 else "active"),
                         f"私有手势或缓存异常 {layout} {side} {order} {n} {f.status}")
            else:
                _owner(w, phase, point)
                _require(not f.ticket or f.observe(), "用户手势被误判为本路操作")
            tick[src] += 1
            expected[node] = doc.translate(doc.original[node], delta)
            if n == 4:
                state = list(committed[-1])
                state[node] = expected[node]
                committed.append(state)
            actual = sample(("peer" if src else "user")+" "+phase, point)
            active = {obj for obj in doc.nodes if obj.children()[0].property("active")}
            wanted = {doc.nodes[nodes[i]] for i in (0, 1) if 2 <= tick[i] <= 4}
            _require(active == wanted and (previous != actual) == (phase == "move")
                     and doc.stack.index() == doc.stack.count() == len(committed)
                     and c.settled() == (len(committed) == 3), "归属、时间或交还状态错误")
            simultaneous |= len(active) == 2
            previous = actual

        final = _image(w)
        _require(final != initial and protected == final.copy((1-side)*split, 0, split, final.height()),
                 "落笔后作品图像或保护区不符")
        c.close()
        for index in (1, 0, 1, 2):
            undo = doc.stack.index() > index+1
            group.undo() if undo else group.redo()
            expected = committed[index]
            path = sample("undo" if undo else "redo")
            _require(doc.stack.index() == index+1 and doc.stack.isClean() == (index == 0), "活动栈回放越界")
            if index != 1:
                _require(path == (original if index == 0 else previous)
                         and _image(w) == (initial if index == 0 else final), "撤销重做未逐像素恢复")
        if record:
            return dict(kind=kind, side=side, order=order, nodes=nodes, frames=frames,
                        views=[(d.center, d.zoom, d.angle) for d in docs])
        return simultaneous


def _refuse(registry, case):
    """从观察到实际接入之间可能已换文档、换对象、重开宏或者已有被动抓取。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, qmlEngine

    with spread(duplicate=True) as (w, group, docs):
        d, other = docs
        pt = _anchor(d, 1)
        info = registry.inspect()
        _require(info, "拒绝用例的前置失败")
        a, b = d.nodes[1:3]
        if case == "foreign_down":
            _owner(w, "down", _anchor(other, 1))
            _require(not registry.inspect(), "另一份作品有未跨过阈值的按下")
            _owner(w, "up", _anchor(other, 1))
        elif case == "overlay":
            # 父级本身未命中，但未裁剪，子项可以接收鼠标事件。
            component = QQmlComponent(qmlEngine(a))
            component.setData(b"""import QtQuick
                Item { width:1; height:428; property int clicks:0
                    MouseArea { width:936; height:428; onPressed:parent.clicks++ }
                }""", QUrl())
            overlay = component.create()
            overlay.setParentItem(w.contentItem())
            fresh = registry.inspect()
            _require(overlay.property("clicks") == 0 and fresh and not registry.bind(fresh[0], pt),
                     "漏掉父项外的输入来源")
            _owner(w, "down", pt)
            _owner(w, "up", pt)
            _require(overlay.property("clicks") == 1, "遮挡对照没有实际拦截交互")
        elif case in ("swap", "aba"):
            start = a.position()
            a.setPosition(b.position())
            if case == "swap":
                b.setPosition(start)
            else:
                a.setPosition(start)
        elif case == "branch":
            d.stack.push(QUndoCommand("外部编辑"))
            d.stack.undo()
            _require(not registry.inspect(), "观察入口覆盖既有重做分支")
        elif case == "macro":
            d.stack.beginMacro("未完成")
            _require(not registry.inspect(), "空宏被当作空闲")
            d.stack.endMacro()
        elif case == "switch":
            group.setActiveStack(other.stack)
            group.setActiveStack(d.stack)
        elif case == "wrong":
            pt = _anchor(other, 1)
        elif case == "missing":
            group.removeStack(other.stack)
        elif case == "second":
            second = QUndoStack(d.frame)
            group.addStack(second)
        elif case == "reparent":
            d.plane.setParentItem(other.outer)
            d.plane.setParentItem(d.outer)
        elif case == "singular":
            d.plane.setScale(0)
            _require(not registry.inspect(), "不可逆变换未被拒绝")
        elif case == "clip":
            d.frame.setWidth(50)
            fresh = registry.inspect()
            _require(not fresh or not registry.bind(fresh[0], pt), "穿越裁剪范围")
        else:
            raise ValueError(case)
        _require(not registry.bind(info[0], pt), "过期或不明确的绑定生效 "+case)


def _start(registry, doc):
    """第二路已经真正移动到第一处确认位置，仍保持捕获。"""
    origin = _anchor(doc, 1)
    c = _lease(registry, origin)
    point = _plus(origin, (-20, 16))
    t = c.flow.advance(c.flow.press(origin), point)
    _require(t and doc.nodes[1].children()[0].property("active"), "原生工具未捕获")
    return c, t, point


def _interfere(registry, case):
    """先有可核实的位移，再模拟跨作品联动、晚回调、越界和布局冲突。"""
    from PySide6.QtGui import QPointingDevice

    with spread(duplicate=True) as (w, group, docs):
        d, other = docs
        c, t, point = _start(registry, d)
        actual = d.path.property("path")
        previous = other.path.property("path")
        if case.startswith("late."):
            def after(transition, event):
                """让宿主在本端收到交还信号后、原生消息完全结束前改变实际命令。"""
                if transition != QPointingDevice.GrabTransition.UngrabPassive:
                    return
                if case == "late.clear":
                    d.stack.clear()
                elif case == "late.push":
                    d.stack.push(QUndoCommand("另一次写入"))
                else:
                    d.stack.setClean()
            c.handlers[1].grabChanged.connect(after)
            c.flow.advance(t, point, release=True)
        elif case == "linked":
            c.flow.advance(t, point, release=True)
            receipt = c.history.receipt[0]
            d.nodes[1].xChanged.connect(lambda: other.stack.push(QUndoCommand("联动")))
            _require(c.history.replay(receipt) == "unknown" and other.stack.count() == 1
                     and not c.settled() and c.history.replay(receipt, redo=True) == "blocked",
                     "另一份作品的历史变动未使回放失效")
            c.close()
            return
        elif case == "outside":
            c.flow.advance(t, _anchor(other, 1))
            _require(c.flow.status != "complete" and c.counts[1] == [1, 1, 1]
                     and d.stack.count() == 1 and actual == d.path.property("path"), "将节点拖出了作品")
            group.undo()
            d.check(d.original)
            c.close()
            return
        elif case == "takeover":
            _owner(w, "down", point)
            end = _plus(point, (19, 12))
            _owner(w, "move", end)
            _owner(w, "up", end)
            _require(c.takeovers == 1 and not c.flow.advance(t, point) and c.settled()
                     and d.stack.count() == 2, "接管或分笔失败")
            group.undo()
            _require(actual == d.path.property("path"), "回退用户修改时越过旧位移")
            group.undo()
            d.check(d.original, _image(w))
            other.check(other.original, _image(w))
            c.close()
            return
        else:
            if case == "zoom":
                scale = d.outer.scale()
                d.outer.setScale(1.1)
                d.outer.setScale(scale)
            elif case == "switch":
                group.setActiveStack(other.stack)
                group.setActiveStack(d.stack)
            elif case == "foreign":
                other.stack.push(QUndoCommand("其它作品"))
            elif case == "move_parent":
                d.outer.setX(d.outer.x()+5)
            else:
                raise ValueError(case)
            c.flow.advance(t, _plus(point, (13, 7)))
        QGuiApplication.processEvents()
        _require(c.flow.status == "unknown" and actual == d.path.property("path")
                 and previous == other.path.property("path") and not c.grabbers and not c.settled()
                 and not d.stack.isClean() and not c.flow.advance(t, point), "冲突被误报成功 "+case)
        c.close()


def _ending(registry, deferred):
    """真实关闭或延迟删除事件。栈销毁会清空历史，故仅核验销毁前是否能完成收尾。"""
    with spread() as (w, group, docs):
        d = docs[0]
        c, _, _ = _start(registry, d)
        actual = d.path.property("path")
        entries = []
        d.stack.indexChanged.connect(entries.append)
        if deferred:
            w.deleteLater()
            QGuiApplication.sendPostedEvents(w, QEvent.DeferredDelete)
            _require(not isValid(c) and not isValid(w), "延迟销毁仍持有目标")
        else:
            w.close()
            _require(c.flow.status == "complete" and not c.grabbers and actual == d.path.property("path"),
                     "关闭时未正确释放工具")
            c.close()
            group.undo()
            d.check(d.original)
        _require(entries and entries[0] == 1 and entries.count(1) == 1
                 and registry.endings[-1] == ("DeferredDelete" if deferred else "Close", True),
                 "销毁前缺少唯一提交证据")


def _windows(registry):
    """另一窗口创建时，旧票不能自动跟到新窗口，新的独立请求应可正常使用。"""
    with spread() as (a, group, docs):
        token = registry.inspect()[0]
        pt = _anchor(docs[0], 1)
        with spread(duplicate=True) as (b, _, sheets):
            _require(QGuiApplication.focusWindow() is b and not registry.bind(token, pt), "跨窗误投")
            c, t, point = _start(registry, sheets[0])
            c.flow.advance(t, point, release=True)
            _require(c.settled() and sheets[0].stack.count() == 1 and not docs[0].stack.count(), "错用旧窗口")
            docs[0].check(docs[0].original)
            c.close()


def _alternate(registry, layout):
    """不相关的鼠标控件可共存。两份同版作品轮换激活，各自保留历史，旧输入不能跨作品跟随。"""
    with spread(layout=layout, duplicate=True) as (w, group, docs):
        control = QQuickItem(w.contentItem())
        control.setSize(docs[0].nodes[0].size())
        control.setAcceptedMouseButtons(Qt.LeftButton)
        moved = []
        for doc in docs:
            group.setActiveStack(doc.stack)
            c, t, point = _start(registry, doc)
            c.flow.advance(t, point, release=True)
            _require(c.settled() and doc.stack.index() == 1, "切换后没有独立提交")
            expected = list(doc.original)
            expected[1] = doc.translate(doc.original[1], (-20, 16))
            moved.append(doc.check(expected, _image(w)))
            c.close()
            _require(not c.flow.advance(t, point), "关闭后旧票仍有效")
        # 整点布局还要逐字节一致。旋转时两侧独立逆映射有浮点尾差，各自回放仍须逐字节还原。
        if layout == 0:
            _require(moved[0] == moved[1], "整点对照下两个作品的序列化应相同")
        for i in (1, 0):
            group.setActiveStack(docs[i].stack)
            group.undo()
            docs[i].check(docs[i].original, _image(w))
            _require(docs[1-i].path.property("path") == moved[1-i], "跨作品撤销")
            group.redo()
            _require(docs[i].path.property("path") == moved[i], "重做未跟随正确作品")


def _guards(registry):
    """每个反例都要有实际的拒绝、归属或终点判据。"""
    cases = {}
    for check, group in (
        (_refuse, ("foreign_down", "overlay", "swap", "aba", "branch", "macro", "switch", "wrong",
                   "missing", "second", "reparent", "singular", "clip")),
        (_interfere, ("late.clear", "late.push", "late.save", "linked", "outside", "takeover",
                      "zoom", "switch", "foreign", "move_parent")),
        (_ending, (False, True)),
    ):
        for case in group:
            check(registry, case)
        cases[check.__name__] = group
    _windows(registry)
    for layout in range(4):
        _alternate(registry, layout)
    return cases


def main():
    """不允许在用户桌面、现有应用或非指定渲染器上运行。"""
    required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software", "QT_QUICK_BACKEND": "software",
                "QML_DISABLE_DISK_CACHE": "1", "QSG_SOFTWARE_RENDERER_FORCE_PARTIAL_UPDATES": "0"}
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("只允许运行离屏全帧对照")
    app = QGuiApplication([])
    disabled = CanvasRegistry()
    with spread() as (w, _, docs):
        info = disabled.inspect()
        _require(info and not disabled.bind(info[0], _anchor(docs[0], 1)), "观察自动获得了写入权")
        scale = w.devicePixelRatio()
    disabled.close()
    reg = CanvasRegistry(allow_position_history=True)
    guards = _guards(reg)
    examples = [_trial(reg, kind, layout, side, "abababbbaa" if side else "abababaabb",
                       bool(layout % 2), record=True)
                for kind, layout, side in product(("curve", "polygon"), range(4), (0, 1))]
    results = [_trial(reg, ("curve", "polygon")[i%2], (i//2)%4, (i//8)%2, order, bool((i//16)%2))
               for i, order in enumerate(_schedules())]
    _require(not app.allWindows() and not reg.shown, "窗口或登记未释放")
    reg.close()
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=scale, orders=len(results),
                          simultaneous=sum(results), guards=guards, examples=examples, endings=reg.endings)))


if __name__ == "__main__":
    main()
