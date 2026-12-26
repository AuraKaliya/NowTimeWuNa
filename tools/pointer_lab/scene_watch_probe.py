"""原生视口的排队释放与变化后复原。只在自建离屏进程驱动真实 Qt 事件循环。"""

from itertools import product
import json

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QPointF, QTimer, SIGNAL, qVersion
from PySide6.QtGui import QUndoCommand
from PySide6.QtWidgets import QApplication, QGraphicsRectItem

from shiboken6 import isValid

from .handle_probe import _check, _dual, _frame, _offscreen, _positions, _trial
from .scene_watch import SceneWatchHost


def _settle(host):
    """由测试进程提供最外层事件循环。计时器只结束等待，不作为发布条件。"""
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(4)
    timer.timeout.connect(lambda: loop.quit() if host.release.state != "waiting" else None)
    timer.start()
    stop = QTimer()
    stop.setSingleShot(True)
    stop.timeout.connect(loop.quit)
    stop.start(1800)
    loop.exec()
    timer.stop()
    stop.stop()
    _check(not host.armed and not host.timeout.isActive() and host.release.state != "waiting", "释放没有结束")


def _drain():
    """仅供夹具在进入待测阶段前排空先前事件。被测入口不主动抽取事件。"""
    for _ in range(4):
        QApplication.processEvents()


def _begin(host, event):
    """保持原主端的多选与焦点，第二设备产生一个待发布的句柄位移。"""
    down = event(1, "down")
    token = host.prepare(down)
    _check(token and host.submit(token, 0, down) and host.submit(token, 1, event(1, "move", 1)), "缺少预览")
    return token


def _request(host, event, token):
    """确认释放刚受理时，重复释放不能增加命令或替换等待中的请求。"""
    up = event(1, "up", 1)
    _check(host.submit(token, 2, up), "释放没有排队")
    req = host.release
    _check(req.state == "waiting" and req.token is token and not host.submit(token, 2, up)
           and host.release is req and host.stack.count() == 0, "请求未执行就增加了历史")
    return req


def _tree(scene):
    """核对接入过程中真实父子关系和各成员，防止临时子图元污染宿主序列化。"""
    return {item: (item.parentItem(), tuple(item.childItems())) for item in scene.items()}


def _transient(kind, change, timing):
    """通过现有原生对象直接制造变更，事件通知完全由 Qt 产生。"""
    with _trial(kind, 1, SceneWatchHost) as (host, items, event):
        a, b, c, d = items
        scene, stack = host.scene, host.stack
        if change == "same_parent":
            parent = scene.addRect(0, 0, 4, 4)
        else:
            parent = c
        _drain()
        original = _tree(scene)
        focus = QApplication.focusWidget()
        token = _begin(host, event)
        saw = []

        def alter():
            """一个同步调用内完成两次原生改动。重挂时还检查不改变世界坐标的情况。"""
            root = host.root
            item = d if change == "member" else root
            before = item.scenePos()
            if change in ("parent", "same_parent"):
                item.setParentItem(parent)
                saw.append(item.parentItem() == parent and (item.scenePos() == before) == (change == "same_parent"))
                item.setParentItem(None)
            elif change == "shape":
                rect = item.rect()
                item.setRect(rect.adjusted(0, 0, 7, 9))
                saw.append(item.rect() != rect)
                item.setRect(rect)
            elif change == "rotation":
                item.setRotation(15)
                saw.append(item.rotation() == 15)
                item.setRotation(0)
            else:
                item.moveBy(9, -2)
                saw.append(item.scenePos() != before)
                item.moveBy(-9, 2)
            _check(item.scenePos() == before, "测试条件未复原")

        if timing == "before":
            alter()
        req = _request(host, event, token)
        if timing == "after":
            alter()
        if timing == "queued":
            # 让已投递的绑定复查先执行，随后另一个队列回调才改变现场。
            QApplication.processEvents()
            _check(host.armed and req.state == "waiting", "未进入投递后的观察间隔")
            QTimer.singleShot(0, alter)
        _settle(host)
        _check(saw == [True] and req.state == "region" and stack.index() == stack.count() == 0,
               ("复原后的手势仍然生效", kind, change, timing, saw, req.state))
        _check(_tree(scene) == original and set(scene.selectedItems()) == {a, c}
               and scene.focusItem() is a and QApplication.focusWidget() is focus, "原作品结构、选区或焦点被改变")
        _positions(items, 0, 0, kind == "group")
        _frame(scene, 0, 0, kind == "group")
        return req.state


def _scenario(case):
    """在发布前插入用户动作、宿主历史切换和无几何变化的重绘。"""
    with _trial("rect", 1, SceneWatchHost) as (host, items, event):
        a, b, c, d = items
        stack, scene = host.stack, host.scene
        _drain()
        token = _begin(host, event)
        req = _request(host, event, token)
        hits = []
        if case == "stop":
            _check(host.cancel(token), "排队中的取消无效")
        elif case == "replace":
            _check(host.cancel(token), "未能取消")
            replacement = _begin(host, event)
            _check(not host.cancel(token), "旧取消影响新请求")
            following = _request(host, event, replacement)
        elif case == "selection":
            b.setSelected(True)
            b.setSelected(False)
        elif case == "touch":
            for phase in ("down", "up"):
                QApplication.sendEvent(host.view.viewport(), event(1, phase, source=0))
        elif case == "unrelated":
            d.moveBy(5, 0)
            d.moveBy(-5, 0)
        elif case == "paint":
            b.update()
        elif case == "redraw":
            scene.update()
        elif case == "destination":
            scene.update(b.sceneBoundingRect().translated(0, 56))
        elif case == "camera":
            host.view.scale(1.1, 1.1)
        elif case == "blocked":
            scene.blockSignals(True)
            try:
                b.moveBy(9, 0)
                b.moveBy(-9, 0)
                _drain()
            finally:
                scene.blockSignals(False)
        elif case == "history":
            stack.push(QUndoCommand("主端编辑"))
            stack.undo()
        elif case == "preexisting":
            def earlier():
                """更早登记的空闲回调可以产生新的原生更新。"""
                if hits:
                    return
                hits.append(1)
                b.moveBy(9, 0)
                b.moveBy(-9, 0)

            host.dispatcher.aboutToBlock.connect(earlier)
        elif case == "close":
            QApplication.processEvents()
            _check(host.armed, "没有进入等待")
            host.close()
        elif case == "last_check":
            class Mutator(QGraphicsRectItem):
                """复查事件回调本身改变作品并立即复原。"""

                def sceneEventFilter(self, watched, signal):
                    if signal is host.guard.ping:
                        hits.append(1)
                        b.moveBy(-2, 0)
                        b.moveBy(2, 0)
                    return False

            item = Mutator()
            scene.addItem(item)
            b.installSceneEventFilter(item)
        else:
            raise ValueError(case)

        try:
            _settle(host)
        finally:
            if case == "preexisting":
                host.dispatcher.aboutToBlock.disconnect(earlier)
            if case == "last_check":
                b.removeSceneEventFilter(item)
                scene.removeItem(item)

        states = {"blocked": "silent", "paint": "region", "redraw": "region", "destination": "region", "stop": "cancelled",
                  "replace": "cancelled", "preexisting": "dispatcher", "close": "closed",
                  "unrelated": "committed", "last_check": "region"}
        _check(req.state == states.get(case, "revoked"), (case, req.state))
        if case in ("preexisting", "last_check"):
            _check(hits, "未触发对照回调")
        if case == "replace":
            _check(following.state == "committed", "旧检查事件破坏新请求")
        if case == "history":
            _check(stack.canRedo() and stack.count() == 1 and stack.command(0).text() == "主端编辑", "重做丢失")
        if case == "touch":
            _check(scene.selectedItems() == [b] and scene.focusItem() is b, "用户接管未生效")
        committed = case in ("unrelated", "replace")
        _check(stack.index() == int(committed), (case, "历史数量不符"))
        _positions(items, 0, 16 if committed else 0, False)
        _check(host.dispatcher.receivers(SIGNAL("aboutToBlock()")) == 0, "残留调度器监听")
        return req.state


def _history(kind, detach):
    """同一目标先收到第二路命令，再由用户以原生命令编辑。完整回放不能误删旧记录。"""
    with _trial(kind, 1, SceneWatchHost) as (host, items, event):
        _drain()
        root, stack = host.root, host.stack
        start = root.pos()
        token = _begin(host, event)
        req = _request(host, event, token)
        _settle(host)
        _drain()
        _check(req.state == "committed" and stack.count() == 1 and not host.replay(token), "旧拖动不能直接撤销")
        stack.setClean()
        mark = root.pos()

        class UserEdit(QUndoCommand):
            """用户操作只通过原生栈，不调用接入层的接口。"""

            def redo(self):
                root.setPos(mark.x() + 11, mark.y())

            def undo(self):
                root.setPos(mark)

        stack.push(UserEdit("用户移动"))
        _check(host.prepare_replay(token) is None, "不能跨越用户命令")
        if detach:
            host.close()
        path = []
        for op, idx, expected in ((stack.undo, 1, mark), (stack.undo, 0, start),
                                  (stack.redo, 1, mark), (stack.redo, 2, mark + QPointF(11, 0))):
            op()
            path.append(stack.index())
            _check(stack.count() == 2 and stack.index() == idx and root.pos() == expected
                   and stack.cleanIndex() == 1 and stack.isClean() == (idx == 1), (kind, detach, path))
            _check(set(host.scene.selectedItems()) == {items[0], items[2]}, "历史回放改动选择")
        return path


def _history_takeover(redo):
    """已经提交的命令由宿主持有，新的回放请求仍要尊重等待期间的瞬时接管。"""
    with _trial("rect", 1, SceneWatchHost) as (host, items, event):
        _drain()
        token = _begin(host, event)
        _request(host, event, token)
        _settle(host)
        _drain()
        if redo:
            undo = host.prepare_replay(token)
            _check(undo and host.replay(undo), "没有撤销入口")
            _settle(host)
            _drain()
        replay = host.prepare_replay(token, redo=redo)
        _check(replay and host.replay(replay, redo=redo), "回放未受理")
        pending = host.release
        items[1].moveBy(9, 0)
        items[1].moveBy(-9, 0)
        _settle(host)
        _check(pending.state == "region" and not host.replay(replay, redo=redo), "旧回放请求仍生效")
        stack = host.stack
        _check(stack.count() == 1 and stack.index() == int(not redo), "拒绝破坏了合法历史")
        _positions(items, 0, 0 if redo else 16, False)
        (stack.redo if redo else stack.undo)()
        _positions(items, 0, 16 if redo else 0, False)
        return pending.state


def _lifetime(case):
    """队列已准备提交时关闭宿主。销毁事件仍交给 Qt，不能提交，也不能残留回调。"""
    with _trial("rect", 1, SceneWatchHost) as (host, items, event):
        _drain()
        pending = _request(host, event, _begin(host, event))
        QApplication.processEvents()
        _check(host.armed, "没有进入释放等待")
        dispatcher = host.dispatcher
        if case in ("scene", "view", "stack"):
            owner = getattr(host, case)
            owner.deleteLater()
            # 只在自有夹具内确定性地送达这一个销毁事件。
            QCoreApplication.sendPostedEvents(owner, QEvent.DeferredDelete)
            _check(not isValid(owner) and pending.state == "closed", "销毁前未解绑")
            if case == "scene":
                _check(not any(isValid(item) for item in items), "场景销毁后残留图元引用")
        elif case == "clear":
            host.scene.clear()
        elif case == "rebind":
            host.view.setScene(None)
        elif case == "timeout":
            host.timeout.start(0)
            _drain()
        elif case == "nested":
            outer = QEventLoop()

            def enter():
                """宿主进入另一个事件循环，旧请求必须停止。"""
                try:
                    _settle(host)
                finally:
                    outer.quit()

            QTimer.singleShot(0, enter)
            outer.exec()
        if isValid(host):
            _settle(host)
        expected = {"timeout": "timeout", "nested": "revoked", "rebind": "revoked", "clear": "region"}
        _check(pending.state == expected.get(case, "closed") and not dispatcher.receivers(SIGNAL("aboutToBlock()")),
               (case, pending.state))
        if isValid(items[1]):
            _positions(items, 0, 0, False)
        if isValid(host.stack):
            _check(host.stack.count() == 0, "关闭期间发生了写入")
        return pending.state


def _queued_control():
    """两个普通排队回调仍可能早于场景更新。只观察这一反例，不实际提交错误写入。"""
    with _trial() as (host, items, event):
        _drain()
        order = []
        root = host.root
        origin = root.pos()
        host.scene.changed.connect(lambda *_: order.append("region"))

        def change():
            """同一队列轮次的前一个回调产生变更，后一个回调读到原值。"""
            root.moveBy(5, 0)
            root.moveBy(-5, 0)
            order.append("change")

        def read():
            if root.pos() == origin:
                order.append("same")

        class Pair(QObject):
            """两个相同优先级的已投递事件，按原排队顺序执行。"""

            def customEvent(self, event):
                (change if not order else read)()

        pair = Pair()
        for _ in range(2):
            QCoreApplication.postEvent(pair, QEvent(QEvent.User))
        _drain()
        _check(order[:3] == ["change", "same", "region"], order)
        return order[:3]


def probe():
    """按形状、顺序、缩放和变更时点交叉验证，停止与实际完成分别计数。"""
    app = _offscreen()
    app.setQuitOnLastWindowClosed(False)
    dual = {}
    for kind in ("rect", "ellipse", "group", "widget"):
        dual[kind] = 0
        for scale, first, release in product((1, 1.25), (0, 1), (0, 1)):
            _dual(kind, scale, first, release, SceneWatchHost, _settle)
            dual[kind] += 1
    restored = {}
    for kind in ("rect", "ellipse", "group"):
        actions = ("move", "parent", "same_parent", "rotation", "member" if kind == "group" else "shape")
        for change, timing in product(actions, ("before", "after", "queued")):
            restored[f"{kind}.{change}.{timing}"] = _transient(kind, change, timing)
    cases = ("unrelated", "paint", "redraw", "destination", "stop", "replace", "close", "selection",
             "touch", "history", "camera", "last_check", "preexisting", "blocked")
    return dict(platform=app.platformName(), scale=app.devicePixelRatio(), qt=qVersion(), dual=dual, restored=restored,
                boundary={k: _scenario(k) for k in cases}, queued_control=_queued_control(),
                history=[_history(k, detach) for k, detach in product(dual, (False, True))],
                replay=[_history_takeover(redo) for redo in (False, True)],
                lifetime={k: _lifetime(k) for k in ("scene", "view", "stack", "clear", "rebind", "timeout", "nested")})


if __name__ == "__main__":
    print(json.dumps(probe()))
