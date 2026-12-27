"""自动接入验收。行为探测不接收这里的目标行、时序、独立基准或预计结果。"""

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
import json
import os

from PySide6.QtCore import QPoint, QSortFilterProxyModel, Qt, qVersion
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (QApplication, QDataWidgetMapper, QDial, QLineEdit, QListView,
                               QProxyStyle, QSlider, QSpinBox, QWidget)

from .discovered_context import Dispatch, RecordRows, discover, inventory
from .existing_rows import ExistingRows
from .profile_trials import calibrate, describe
from .slot_probe import (_PHASE, _START, _check, _environment, _host, _image, _primary, _routes,
                         _schedules, _solo, _state)
from .value_publication import read_model, workspace


def _map(root, model, w, row):
    """仅用既有的 Qt 数据映射器声明当前视图的选择。"""
    mapper = QDataWidgetMapper(root)
    mapper.setModel(model)
    mapper.setSubmitPolicy(QDataWidgetMapper.ManualSubmit)
    mapper.addMapping(w, 0)
    mapper.setCurrentIndex(row)
    return mapper


@contextmanager
def _scene(kind, *, enabled=True, shift=False):
    """无业务标签的两份映射，只有一份可写。不同布局交换主端和第二路的对象编号。"""
    with workspace((_START[1], 94, _START[0]) if shift else (94, *_START),
                   single_record=enabled) as ports, _host(kind) as host:
        w = host[0]
        root = w.window()
        rows = RecordRows(ports[0].model, root)
        a, b = (2, 0) if shift else (1, 2)
        mapper = _map(root, rows, w, a)
        text = QLineEdit(root)
        text.setObjectName(w.objectName())
        text.setGeometry(24, 270, 100, 32)
        text.show()
        other = QStandardItemModel(1, 1, root)
        other.setData(other.index(0, 0), "control")
        second = _map(root, other, text, 0)
        if shift:
            w.move(57, 26)
        w.setFocus()
        QApplication.processEvents()
        found = inventory(root)
        _check(len(found) == 2 and sum(c.attached for c in found) == 1
               and {m.mapper for m in found} == {mapper, second}, "未知映射被误删或重复")
        yield host, ports, mapper, a, b


def _acquire(host, peer, idx, point, borrow=True):
    """发现期间真实控件、模型和主端事件必须完全不变。"""
    w, _, _, audit = host

    def receipt():
        """从现有窗口和作品取快照，不调用待测接入器的状态读取函数。"""
        return (_state(w), _environment(), list(audit.events), list(audit.signals), read_model(peer.model),
                _image(w))

    before = receipt()
    result, context = discover(w.window(), w.mapTo(w.window(), QPoint(*point)), peer, idx, allow_borrow=borrow)
    _check(before == receipt(), "行为发现干扰了真实对象")
    return result, context


def _trial(kind, solo, order, shift, cancel, detail):
    """主端经窗口原路径，第二路只有根部命中、显式的对象行号及受限作品端口。"""
    with _scene(kind, shift=shift) as (host, (owner, peer), mapper, primary, secondary):
        w, model, delegate, audit = host
        report, ctx = _acquire(host, peer, secondary, solo[1][0][0])
        _check(ctx is not None and report.reason == "candidate", report)
        root = w.window()
        source = owner.model
        tick = [0, 0]
        first = second = None
        original = owner.snapshot()
        published, versions = list(original), [0]*3
        actual = (_START[0], _START[0], False)
        evidence, notices = [], []
        source.dataChanged.connect(lambda *_: notices.append(read_model(source)))
        for key in order:
            side = int(key == "b")
            n = tick[side]
            tick[side] += 1
            phase = _PHASE[n]
            path, baseline = solo[side]
            expected, signals, events = baseline[n]
            old = len(audit.signals), len(audit.events)
            if not side:
                if n == 0:
                    first = owner.prepare(primary)
                actual = _primary(w, model, delegate, 0, phase, path[n])
                _check(actual == expected and owner.preview(first, actual[0]), "原工具响应偏移")
                if phase == "up":
                    _check(owner.commit(first) == "committed", "用户无法结算")
                    published[primary] = expected[0]
                    versions[primary] += 1
            else:
                before = _environment(), _image(w)
                position = w.mapTo(root, QPoint(*path[n]))
                if phase == "down":
                    second = ctx.begin(position)
                    _check(second is not None, "不能独立按下")
                elif phase == "move":
                    _check(ctx.move(second, position), "不能继续拖动")
                elif cancel:
                    _check(ctx.cancel(second), "无法独立取消")
                else:
                    _check(ctx.finish(second, position) == "committed", "无法发布第二路")
                    published[secondary] = expected[0]
                    versions[secondary] += 1
                _check((ctx.preview == expected[0] if phase != "up" else ctx.preview is None)
                       and before == (_environment(), _image(w)), "预览不符或干扰原画面")
            public = tuple(published), tuple(versions)
            _check(not ctx.invalid and _state(w) == actual and mapper.currentIndex() == primary
                   and audit.signals[old[0]:] == ([] if side else signals)
                   and audit.events[old[1]:] == ([] if side else events)
                   and read_model(source) == owner.state() == peer.state() == public
                   and len(notices) == sum(versions) and (not notices or notices[-1] == public)
                   and tuple(mapper.model().index(i).data(Qt.EditRole) for i in range(3)) == public[0],
                   (kind.__name__, order, side, n, _state(w), actual, public, notices))
            if detail:
                evidence.append(dict(key=key, phase=phase, local=path[n], owner=actual, peer=ctx.preview,
                                     public=public, notices=len(notices)))
        _check(ctx.undo() == ("blocked" if cancel else "committed"), "无法只撤回第二路")
        if not cancel:
            versions[secondary] += 1
            published[secondary] = original[secondary]
        after = read_model(source)
        _check(after == (tuple(published), tuple(versions)) and _state(w) == actual
               and ctx.undo() == "blocked" and not ctx.cancel(second), "误撤用户或票据复用")
        ctx.close()
        _check(owner.undo_last(expected=first) == "committed" and owner.snapshot() == original
               and w.value() == original[primary], "原端撤回未恢复作品与视图")
        return dict(order=order, cancel=cancel, finding=asdict(report), primary=primary, secondary=secondary,
                    trace=evidence, afterPeerUndo=after, final=peer.state())


def _shifted_reference(kind, row):
    """非整数设备比例下窗口原点影响局部浮点尾数。以相同偏移单独采样，不放宽收件比较。"""
    with _host(kind, row) as (w, model, delegate, audit):
        w.move(57, 26)
        QApplication.processEvents()
        path = _routes(w, 1)[row]
        result = []
        for phase, point in zip(_PHASE, path, strict=True):
            ns, ne = len(audit.signals), len(audit.events)
            state = _primary(w, model, delegate, row, phase, point)
            result.append((state, audit.signals[ns:], audit.events[ne:]))
        return path, result



def _existing(kind, solo, order, cancel):
    """原宿主直接编辑两行独立整数。第二路只能改变本行一次，不替换模型、映射器或主端委托。"""
    with _host(kind) as (w, model, delegate, audit):
        root = w.window()
        mapper = _map(root, model, w, 0)
        peer = ExistingRows(model, controlled=True)
        before = tuple(model.item(i) for i in range(2))
        finding, ctx = discover(root, w.mapTo(root, QPoint(*solo[1][0][0])), peer, 1, allow_borrow=True)
        _check(ctx is not None, finding)
        expected, current = list(_START), (_START[0], _START[0], False)
        counts, ticket, frame_count = [0, 0], None, 0
        for key in order:
            i = int(key == "b")
            n = counts[i]
            counts[i] += 1
            phase = _PHASE[n]
            path, reference = solo[i]
            state, signals, events = reference[n]
            ns, ne, nc = len(audit.signals), len(audit.events), len(audit.changes)
            changed = False
            if not i:
                # 保留原宿主在每一个原生事件后通过委托写回当前行的行为。
                current = _primary(w, model, delegate, 0, phase, path[n])
                changed = expected[0] != state[0]
                expected[0] = state[0]
                _check(current == state, "原生编辑器没有继续")
            else:
                position = w.mapTo(root, QPoint(*path[n]))
                if phase == "down":
                    ticket = ctx.begin(position)
                    _check(ticket is not None, "无法借用原有模型")
                elif phase == "move":
                    _check(ctx.move(ticket, position), "原有模型预览失败")
                elif cancel:
                    _check(ctx.cancel(ticket), "无法取消原有模型的草稿")
                else:
                    _check(ctx.finish(ticket, position) == "committed", "原有模型拒绝单格发布")
                    expected[1], changed = state[0], True
                _check(ctx.preview == (None if phase == "up" else state[0]), "第二路值与基准不符")
            _check(audit.signals[ns:] == ([] if i else signals) and audit.events[ne:] == ([] if i else events)
                   and len(audit.changes)-nc == int(changed) and (not changed or audit.changes[-1][:2] == (i, i))
                   and mapper.model() is model and mapper.currentIndex() == 0 and _state(w) == current
                   and all(model.item(r) is item for r, item in enumerate(before))
                   and tuple(model.index(r, 0).data(Qt.EditRole) for r in range(2)) == tuple(expected),
                   ("原有模型异常", key, phase, audit.changes[nc:]))
            frame_count += 1
        _check(ctx.undo() == ("blocked" if cancel else "committed")
               and peer.snapshot() == (expected[0], _START[1]) and _state(w) == current,
               "撤回影响用户")
        ctx.close()
        peer.close()
        return frame_count


def _matrix(kind):
    """独立单路基准来自原窗口，覆盖两种布局、两种松手顺序和中途退出。"""
    solo = [[_solo(kind, 1, row) for row in (0, 1)], [_shifted_reference(kind, row) for row in (0, 1)]]
    counts, samples = Counter(), []
    for i, order in enumerate(_schedules()):
        shifted = order.startswith("b")
        for cancel in (False, True):
            detail = order in ("aabbabbbaa", "bbaabaaabb")
            sample = _trial(kind, solo[int(shifted)], order, shifted, cancel, detail)
            counts["cancel" if cancel else "publish"] += 1
            counts[sample["finding"]["route"]] += 1
            if detail:
                samples.append(sample)
        counts["original_frames"] += _existing(kind, solo[0], order, bool(i % 2))
        counts["original_cancel" if i % 2 else "original_commit"] += 1
    return dict(counts=dict(counts), samples=samples)


def _proxy(root, rows):
    """另一个无焦点滑块经两层原生代理映射到同一份作品。"""
    first, last = QSortFilterProxyModel(root), QSortFilterProxyModel(root)
    first.setSourceModel(rows)
    last.setSourceModel(first)
    mirror = QSlider(Qt.Horizontal, root)
    mirror.setFocusPolicy(Qt.NoFocus)
    mirror.setRange(0, 1000)
    mirror.setGeometry(540, 50, 220, 48)
    mirror.show()
    return _map(root, last, mirror, 2)


def _revoked():
    """端口撤销后，临时模型也不得再收到来自原旋钮的新值。"""
    results = {}
    path, _ = _solo(QDial, 1, 1)
    for mode in ("close", "cancel", "change"):
        with _host(QDial) as (w, model, _, audit):
            root = w.window()
            mapper = _map(root, model, w, 0)
            peer = ExistingRows(model, controlled=True)
            a, b = (w.mapTo(root, QPoint(*p)) for p in path[:2])
            info, ctx = discover(root, a, peer, 1, allow_borrow=True)
            _check(ctx and info.route == "borrow", "缺少借用基准")
            t = ctx.begin(a)
            _check(t is not None, "按下失败")
            calls = []
            ctx._model.dataChanged.connect(lambda *_: calls.append(True))
            if mode == "close":
                peer.close()
            elif mode == "cancel":
                _check(peer.cancel(t), mode)
            else:
                model.setData(model.index(1, 0), 413)
            before = len(audit.changes), _state(w)
            _check(not ctx.move(t, b) and not calls and ctx.invalid and mapper.currentIndex() == 0
                   and before == (len(audit.changes), _state(w)), "撤销后仍然借用了工具")
            results[mode] = len(calls)
            ctx.close()
            peer.close()
    return results


def _other_editor_guards():
    """已有视图的在编值尚未进入模型，手势开始前及中途均不可刷新它。"""
    results = {}
    path, _ = _solo(QSlider, 1, 1)
    for mode in ("view", "proxy_view", "unowned", "late_view", "late_unowned"):
        with _host(QSlider) as (w, model, _, audit):
            root = w.window()
            mapper = _map(root, model, w, 0)
            peer = ExistingRows(model, controlled=True)
            a, b, c = (w.mapTo(root, QPoint(*path[i])) for i in (0, 1, 3))
            late = mode.startswith("late")
            if late:
                finding, ctx = discover(root, a, peer, 1)
                _check(ctx is not None, (mode, finding))
                ticket = ctx.begin(a)
                _check(ticket and ctx.move(ticket, b), "第二路尚未进入预演")
            if mode.endswith("unowned"):
                field = QSlider(Qt.Horizontal, root)
                field.setRange(0, 1000)
                field.setGeometry(16, 170, 400, 36)
                field.show()
                extra = _map(None, model, field, 1)
            else:
                target = model
                if mode == "proxy_view":
                    target = QSortFilterProxyModel(root)
                    target.setSourceModel(model)
                other = QListView(root)
                other.setGeometry(16, 170, 400, 100)
                other.setModel(target)
                other.show()
                other.openPersistentEditor(target.index(1, 0))
                field = other.findChild(QSpinBox)
            w.setFocus()
            field.setValue(915)
            _check(model.index(1, 0).data() == 700 and field.value() == 915, "缺少在编值")
            before = len(audit.changes)
            if late:
                result = ctx.finish(ticket, c)
            else:
                finding, ctx = discover(root, a, peer, 1)
                result = finding.reason
            _check(result == ("blocked" if late else "mapping") and len(audit.changes) == before
                   and field.value() == 915 and model.index(1, 0).data() == 700
                   and mapper.currentIndex() == 0, (mode, result, field.value()))
            if ctx:
                ctx.close()
            if mode.endswith("unowned"):
                extra.clearMapping()
            peer.close()
            results[mode] = result
    return results


def _existing_guards():
    """身份相同的错觉不能带过新绑定、提交或撤回。次端对原生格只持临时观察权。"""
    results = {}
    path, _ = _solo(QSlider, 1, 1)
    for mode in ("stale", "pending", "undo", "conflict", "silent"):
        with _host(QSlider) as (w, model, _, audit):
            root = w.window()
            mapper = _map(root, model, w, 0)
            peer = ExistingRows(model, controlled=True)
            a, b, c = (w.mapTo(root, QPoint(*path[i])) for i in (0, 1, 3))
            if mode == "stale":
                old_item = model.takeItem(1, 0)
                model.setItem(1, 0, old_item.clone())
            finding, ctx = discover(root, a, peer, 1)
            if mode == "stale":
                _check(ctx is None and finding.reason == "stale", "接受了已失效的端口")
                results[mode] = finding.reason
                peer.close()
                continue
            _check(ctx is not None, (mode, finding))
            ticket = ctx.begin(a)
            _check(ticket is not None and ctx.move(ticket, b), "普通行预演失败")
            target = model.index(1, 0)
            if mode == "undo":
                _check(ctx.finish(ticket, c) == "committed", "普通行没有写入")
            if mode in ("undo", "pending"):
                old_item = model.takeItem(1, 0)
                model.setItem(1, 0, old_item.clone())
            else:
                model.blockSignals(mode == "silent")
                model.setData(target, 379)
                if mode == "conflict":
                    model.setData(target, _START[1])
                model.blockSignals(False)
            before = (model.index(1, 0).data(), len(audit.changes), _state(w))
            result = ctx.undo() if mode == "undo" else ctx.finish(ticket, c)
            _check(result == ("conflict" if mode == "conflict" else "blocked")
                   and mapper.currentIndex() == 0 and ctx.undo() == "blocked"
                   and before == (model.index(1, 0).data(), len(audit.changes), _state(w)), (mode, result))
            results[mode] = result
            ctx.close()
            peer.close()
    return results


def _guards():
    """同一控件的能力发现、写授权与最终发布分别验收。"""
    results = {}
    paths, _ = _solo(QSlider, 1, 1)
    for mode in ("readonly", "wrong", "same", "changed_back", "proxy", "late_proxy", "range", "unmapped",
                 "tracking", "noisy", "blocked", "callback", "overlap", "outside", "cancel", "undo"):
        with _scene(QSlider, enabled=mode != "readonly") as (host, ports, mapper, primary, secondary):
            owner, peer = ports
            w = host[0]
            root = w.window()
            if mode == "proxy":
                shadow = _proxy(root, mapper.model())
            elif mode == "unmapped":
                mapper.removeMapping(w)
            elif mode == "tracking":
                w.setTracking(False)
            elif mode == "same":
                secondary = primary
            elif mode == "wrong":
                with workspace((94, 250, 700), single_record=True) as other:
                    report, ctx = _acquire(host, other[1], secondary, paths[0])
                    _check(not ctx and report.reason == "scope", "接入错误作品")
                    results[mode] = report.reason
                    continue
            report, ctx = _acquire(host, peer, secondary, paths[0])
            if mode in ("same", "proxy", "tracking", "unmapped"):
                _check(ctx is None, "权限或映射不足仍可接入")
                results[mode] = report.reason
                continue
            _check(ctx and report.route == "style", (mode, report))
            start, mid, end = (w.mapTo(root, QPoint(*paths[i])) for i in (0, 1, 3))
            ticket = ctx.begin(start)
            if mode == "readonly":
                _check(not ticket and owner.versions() == (0, 0, 0), "能力探测放宽了授权")
                ctx.close()
                results[mode] = "no_ticket"
                continue
            _check(ticket and ctx.move(ticket, mid), "保护基线不成立")
            if mode == "changed_back":
                mapper.setCurrentIndex(secondary)
                mapper.setCurrentIndex(primary)
            elif mode == "late_proxy":
                shadow = _proxy(root, mapper.model())
            elif mode == "range":
                w.setMaximum(1200)
                w.setMaximum(1000)
            elif mode == "blocked":
                peer.model.blockSignals(True)
            elif mode == "callback":
                peer.model.itemChanged.connect(lambda *_: ctx.undo())
            elif mode == "overlap":
                cover = QWidget(root)
                cover.setGeometry(w.geometry())
                cover.show()
            elif mode == "outside":
                end = QPoint(root.width()+1, 20)
            elif mode == "cancel":
                _check(ctx.cancel(ticket), "未能取消")
            elif mode == "noisy":
                def pulse(*_):
                    """模拟同步发布改变了原控件又恢复，最终值一致也不能判为隔离。"""
                    original = w.value()
                    w.setValue(original+20)
                    w.setValue(original)
                peer.model.dataChanged.connect(pulse)
            before = []
            peer.model.itemChanged.connect(lambda *_: before.append(
                (read_model(peer.model)[0], tuple(mapper.model().index(i).data(Qt.EditRole) for i in range(3)))))
            status = ctx.finish(ticket, end)
            if mode == "blocked":
                peer.model.blockSignals(False)
            if mode in ("noisy", "callback", "undo"):
                _check(len(before) == 1 and before[0][0] == before[0][1], "通知出现撕裂")
                _check(status == ("uncertain" if mode == "noisy" else "committed"), status)
                if mode == "undo":
                    next_edit = owner.prepare(secondary)
                    _check(owner.preview(next_edit, 519) and owner.commit(next_edit) == "committed",
                           "未能模拟用户后续写入")
                    status = ctx.undo()
                    _check(status == "conflict" and owner.snapshot()[secondary] == 519, "覆盖用户的新操作")
            else:
                _check(status == "blocked" and not before and owner.versions() == (0, 0, 0), (mode, status))
            _check(ctx.finish(ticket, end) == "blocked", "允许再次执行旧票")
            ctx.close()
            results[mode] = status
    with _scene(QDial) as (host, (_, peer), _, _, idx):
        report, ctx = _acquire(host, peer, idx, (86, 40), False)
        _check(report.reason == "permission" and not ctx, "临时借用必须另获授权")
        results["borrowing"] = report.reason
    return results


def _style_guard(app):
    """样式的可变对象名不参加身份判断。只接受同类原生样式。"""
    app.style().setObjectName("different")
    with _host(QSlider) as (w, *_):
        _check(describe(w).style == "fusion", "样式名被临时对象名替代")
    alias = QProxyStyle("Fusion")
    alias.setObjectName("fusion")
    app.setStyle(alias)
    with _host(QDial) as (w, *_):
        _check(describe(w) is None, "误认代理样式")
    app.setStyle("Fusion")


def main():
    """只接受独立软件离屏应用，所有鼠标事件都在自建宿主窗口内。"""
    expected = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    if QApplication.instance() or any(os.environ.get(k) != v for k, v in expected.items()):
        raise RuntimeError("需要自建软件离屏进程")
    app = Dispatch([])
    _check(app.platformName() == "offscreen", "不是离屏窗口")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    matrix = {kind.__name__: _matrix(kind) for kind in (QSlider, QDial)}
    guards = _guards()
    originals = _existing_guards()
    other_editors = _other_editor_guards()
    revoked = _revoked()
    _style_guard(app)
    info = calibrate.cache_info()
    _check(not app.allWindows() and not app.mouseButtons() and info.misses == 2 and info.hits >= 998,
           "存在残留或重复校准")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                          matrix=matrix, guards=guards, originals=originals,
                          editors=other_editors, revoked=revoked,
                          calibrated=info.misses, reused=info.hits), allow_nan=False))


if __name__ == "__main__":
    main()
