"""离屏对照单个 QSlider 的真实窗口输入和外置手柄状态。"""

from collections import Counter
from itertools import product
import json
import os

from PySide6.QtCore import QPoint, Qt, qVersion
from PySide6.QtGui import QPointingDevice
from PySide6.QtWidgets import QApplication, QSlider, QStyle, QStyleFactory, QStyleOptionSlider, QWidget

from .handle_context import HandleContext
from .slot_probe import (_PHASE, _START, _check, _environment, _host, _image, _mouse, _primary,
                         _routes, _rows, _schedules, _solo, _state)


def _configure(w, layout):
    """附加样式组故意改变方向、刻度、大小和范围，前两组保留上一轮原样。"""
    if layout is not None:
        vertical, rtl, inverted = layout
        w.setOrientation(Qt.Vertical if vertical else Qt.Horizontal)
        dimensions = (60, 220) if vertical else (450, 60)
        w.resize(*dimensions)
        w.setLayoutDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
        w.setInvertedAppearance(inverted)
        w.setRange(-1700, 4600)
        w.setSingleStep(13)
        w.setPageStep(137)
        w.setTickPosition(QSlider.TicksBothSides)
        w.setTickInterval(421)
        QApplication.processEvents()


def _native(layout, row):
    """以真实单路窗口轨迹作验收基准。额外覆盖跨出控件至两端再返回。"""
    with _host(QSlider, row) as (w, model, delegate, audit):
        _configure(w, layout)
        option = QStyleOptionSlider()
        w.initStyleOption(option)
        handle = w.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, w)
        vertical = layout[0]
        delta = (2, -2)[row]
        start = handle.center() + (QPoint(0, delta) if vertical else QPoint(delta, 0))
        path = [start.toTuple()]
        if vertical:
            path.extend([(20, 249), (20, -12), (26, 65 + 43 * row)])
        else:
            path.extend([(560, 25), (-12, 25), (130 + 90 * row, 22)])
        path.append(path[-1])
        states = []
        for phase, point in zip(_PHASE, path, strict=True):
            ns, ne = len(audit.signals), len(audit.events)
            state = _primary(w, model, delegate, row, phase, point)
            _check(state[0] == state[1] == _rows(model)[row] and state[2] == (phase != "up"),
                   "原生轨迹没有抓住或释放手柄")
            states.append((state, audit.signals[ns:], audit.events[ne:]))
        _check({states[i][0][0] for i in (1, 2)} == {w.minimum(), w.maximum()}, "没有覆盖两端行程")
        return path, states


def _trial(solo, order, *, layout=None, stop=0, detail=False):
    """主端始终走窗口。第二路只交出最终值，取消时不改模型。"""
    with _host(QSlider) as (w, model, delegate, audit):
        _configure(w, layout)
        tick = [0, 0]
        owner = (_START[0], _START[0], False)
        published = _START[1]
        trace = []
        context = HandleContext(w, _rows(model)[1])
        rect = context.handle_rect()
        _check(not rect.isEmpty() and context.hit_test(solo[1][0][0])
               and not audit.signals and not audit.changes, "查询手柄失败或改变了主端")
        both = resumed = False
        for actor in order:
            side = int(actor == "b")
            n = tick[side]
            tick[side] += 1
            point, phase = solo[side][0][n], _PHASE[n]
            expected, signals, events = solo[side][1][n]
            before = _rows(model)
            ns, ne, nc = len(audit.signals), len(audit.events), len(audit.changes)
            if side:
                env, image = _environment(), _image(w)
                value = context.post(phase, point)
                if stop and n >= stop:
                    _check(value is None, "取消后的迟到帧重新生效")
                else:
                    _check((value, value, context.held) == expected,
                           f"第二路与原生单路不等价 {layout} {order} {point} {value} {expected} {context.reason}")
                    if stop and n + 1 == stop:
                        context.cancel()
                    elif phase == "up":
                        _check(context.reason == "released" and not context.held, "次端未释放")
                        _check(model.setData(model.index(1, 0), value, Qt.EditRole), "模型未接受次端值")
                        published = expected[0]
                QApplication.processEvents()
                _check(env == _environment() and image == _image(w), "窗口焦点、抓取或控件像素被改动")
            else:
                resumed |= context.closed and phase == "move"
                owner = expected
                value = _primary(w, model, delegate, 0, phase, point)[0]
            both |= context.held and w.isSliderDown()
            _check(_state(w) == owner and _rows(model) == (owner[0], published), "实际主端或模型值不符")
            _check(audit.signals[ns:] == ([] if side else signals)
                   and audit.events[ne:] == ([] if side else events), "主端信号或收件出现差异")
            current = _rows(model)[side]
            notice = [(side, side, current, owner)] if current != before[side] else []
            _check(audit.changes[nc:] == notice and QApplication.focusWidget() is w
                   and QApplication.focusWindow() is w.window().windowHandle()
                   and bool(QApplication.mouseButtons() & Qt.LeftButton) == owner[2],
                   "模型通知、焦点或按键缓存异常")
            if detail:
                trace.append(dict(actor=actor, phase=phase, point=point, value=value, owner=_state(w),
                                  rows=_rows(model), held=context.held, reason=context.reason,
                                  signals=audit.signals[ns:], events=audit.events[ne:]))
        _check(context.closed and context.reason == ("cancelled" if stop else "released")
               and context.post("up", solo[1][0][-1]) is None and not context.hit_test(rect.center()),
               "失效手势仍接受操作")
        return dict(order=order, overlap=both, resumed=resumed, stop=stop, handle=rect.getRect(), trace=trace)


def _matrix(variant):
    """复用上一轮的两条原始对照轨迹，并在每个交叠顺序中分别试验四个取消点。"""
    solo = [_solo(QSlider, variant, i) for i in (0, 1)]
    passed = Counter()
    examples = []
    for order in _schedules():
        for stop in range(5):
            detail = order == "aabbabbbaa" and stop in (0, 2)
            result = _trial(solo, order, stop=stop, detail=detail)
            passed["cancel" + str(stop) if stop else "normal"] += 1
            if not stop:
                passed["both"] += result["overlap"]
                passed["resumed"] += result["resumed"]
            if detail:
                examples.append(result)
    _check(passed["normal"] == passed["both"] == 250 and passed["resumed"] == 55
           and sum(passed[f"cancel{i}"] for i in range(1, 5)) == 1000, "轨迹覆盖不完整")
    return dict(variant=variant, passed=dict(passed), solo=solo, examples=examples)


def _styles(app):
    """每个安装的内置样式核对横竖、左右布局和反向显示的组合。"""
    groups = []
    for name in QStyleFactory.keys():
        _check(app.setStyle(name), "样式初始化失败")
        layouts = []
        for layout in product((False, True), repeat=3):
            solo = [_native(layout, row) for row in (0, 1)]
            orders = ("aabbabbbaa", "bbaabaaabb", "ababababab")
            sample = _trial(solo, orders[0], layout=layout, detail=True)
            for order in orders[1:]:
                _trial(solo, order, layout=layout)
            layouts.append(dict(layout=layout, orders=orders, path=solo[1][0],
                                native=[row[0][0] for row in solo[1][1]],
                                actual=[t["value"] for t in sample["trace"] if t["actor"] == "b"]))
        groups.append(dict(style=name, layouts=layouts))
    app.setStyle("Fusion")
    return groups


def _release(mode, moves, end, expect_extra):
    """逐事件核对直发松手、明确先移动再松手、QTest 窗口松手三条入口。"""
    with _host(QSlider, 1) as (w, model, delegate, audit):
        start = QPoint(*_routes(w, 1)[1][0])
        incoming = [("down", start)] + [("move", start + QPoint(dx, 0)) for dx in moves]
        endpoint = start + QPoint(end, 0)
        if mode == "moveThenRelease":
            incoming.append(("move", endpoint))
        native = w.window().windowHandle()
        for phase, point in incoming + [("up", endpoint)]:
            if mode == "qtest":
                _primary(w, model, delegate, 1, phase, point.toTuple())
            else:
                local = w.mapTo(w.window(), point)
                event = _mouse(native, QPointingDevice.primaryPointingDevice(), phase, local.toTuple())
                QApplication.sendEvent(native, event)
                delegate.setModelData(w, model, model.index(1, 0))
        observed = _rows(model)[1]
        _check(_state(w) == (observed, observed, False), "原窗口释放后模型未同步")
        delivered, signals = audit.events, audit.signals

    # 复合入口的末次移动来自显式测试输入。决策不读取原生轨迹或预期值。
    if mode == "qtest" and expect_extra:
        incoming.append(("move", endpoint))
    incoming.append(("up", endpoint))
    kinds = dict(down="MouseButtonPress", move="MouseMove", up="MouseButtonRelease")
    _check(delivered == [(True, kinds[phase], *point.toTuple(), True) for phase, point in incoming],
           f"实际窗口收件顺序变化 {mode} {moves} {end} {delivered}")
    with _host(QSlider) as (w, model, _, audit):
        context = HandleContext(w, _rows(model)[1])
        frames = []
        for phase, point in incoming:
            value = context.post(phase, point)
            _check(value is not None and _rows(model) == _START, "未发布的第二路修改了模型")
            if phase == "up":
                _check(model.setData(model.index(1, 0), value, Qt.EditRole), "第二路模型拒绝提交")
            frames.append(dict(phase=phase, point=point.toTuple(), value=value, published=_rows(model)[1]))
        _check(_rows(model)[1] == observed and context.closed and not context.held and
               not audit.events and not audit.signals and _state(w) == (_START[0], _START[0], False),
               "第二路与真实收件的终值不符或干扰主端")
        return dict(mode=mode, moves=moves, end=end, received=delivered, signals=signals,
                    native=observed, projected=frames)


def _releases():
    """无位移、不同终点、返回起点以及松手点与末次移动相同。"""
    cases = (((), 0, False), ((25,), 31, True), ((25,), 0, False), ((25,), 25, True))
    results = [_release(mode, moves, end, extra) for moves, end, extra in cases
               for mode in ("direct", "moveThenRelease", "qtest")]
    _check(results[0]["native"] == results[2]["native"] == _START[1]
           and results[3]["native"] != results[4]["native"] == results[5]["native"]
           and results[6]["native"] == results[8]["native"] != results[7]["native"],
           "未形成不同的松手语义")
    return results


def _guards():
    """只读探测、遮挡、失效、布局切换、错误帧及迟到事件的负对照。"""
    rejected = {}
    mutations = {
        "range": lambda w: w.setMaximum(1100),
        "step": lambda w: w.setSingleStep(5),
        "inverted": lambda w: w.setInvertedAppearance(True),
        "rtl": lambda w: w.setLayoutDirection(Qt.RightToLeft),
        "axis": lambda w: w.setOrientation(Qt.Vertical),
        "size": lambda w: w.resize(340, 60),
        "position": lambda w: w.move(40, 40),
        "disabled": lambda w: w.setEnabled(False),
        "hidden": lambda w: w.hide(),
        "tracking": lambda w: w.setTracking(False),
        "style": lambda w: w.setStyleSheet("QSlider::handle:horizontal { width: 25px; }"),
    }
    for name, mutate in mutations.items():
        with _host(QSlider) as (w, model, _, audit):
            context = HandleContext(w, _START[1])
            press = context.handle_rect().center()
            _check(context.post("down", press) is not None, "变化前未建立逻辑抓取")
            mutate(w)
            before = _state(w), _rows(model), len(audit.signals), _environment()
            _check(context.post("move", press) is None and context.reason == "stale"
                   and context.post("up", press) is None and not context.held and context.closed
                   and before == (_state(w), _rows(model), len(audit.signals), _environment()),
                   f"环境已变仍操作 {name}")
            rejected[name] = context.reason

    with _host(QSlider) as (w, model, _, audit):
        for invalid in (-1, 1001, False, 1.0):
            _check(HandleContext(w, invalid).reason == "unsupported", "接受了无效初值")
        cases = (("noPress", "move", (100, 30)), ("groove", "down", (200, 30)),
                 ("fraction", "down", (348.5, 29)), ("flag", "down", (True, 29)),
                 ("outside", "down", (2**49, 30)))
        for name, phase, point in cases:
            context = HandleContext(w, 700)
            _check(context.post(phase, point) is None and context.closed, "非法帧仍执行")
            rejected[name] = context.reason

        for name, phase, outside in (("double", "down", False), ("leaveWindow", "move", True)):
            context = HandleContext(w, 700)
            press = context.handle_rect().center()
            _check(context.post("down", press) is not None
                   and context.post(phase, (-42, 20) if outside else press) is None
                   and context.post("up", press) is None and not context.held, "失效后仍可继续")
            rejected[name] = context.reason

        context = HandleContext(w, 700)
        rect = context.handle_rect()
        cover = QWidget(w.window())
        cover.setGeometry(rect.translated(w.pos()))
        cover.show()
        _check(not context.hit_test(rect.center()) and not context.closed, "未识别手柄遮挡")
        cover.hide()
        _check(context.hit_test(rect.center()), "只读探测消费了手势")
        cover.show()
        _check(context.post("down", rect.center()) is None and context.reason == "miss", "错误穿透覆盖层")
        rejected["covered"] = context.reason
        cover.hide()
        context = HandleContext(w, 700)
        _check(context.post("down", rect.center()) is not None and not audit.signals and not audit.events
               and not audit.changes and _rows(model) == _START, "无效输入影响了主端")
    _check(context.post("move", rect.center()) is None and context.reason == "stale", "宿主销毁后仍能续拖")
    rejected["destroyed"] = context.reason
    return rejected


def main():
    """仅允许专用软件离屏测试进程。结果仅含合成数据、原生对照与拒绝原因。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    _check(QApplication.instance() is None and all(os.environ.get(k) == v for k, v in required.items()),
           "请使用专用软件离屏进程")
    app = QApplication([])
    _check(app.platformName() == "offscreen", "未启用离屏后端")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    groups = [_matrix(variant) for variant in (0, 1)]
    styles = _styles(app)
    releases = _releases()
    guards = _guards()
    _check(not app.allWindows() and not app.mouseButtons(), "存在未释放的窗口或按键")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), groups=groups,
                          styles=styles, releases=releases, rejected=guards)))


if __name__ == "__main__":
    main()
