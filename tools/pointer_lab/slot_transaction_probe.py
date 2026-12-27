"""一个原生旋钮借给两笔实际编辑，离屏核对私有预览、作品发布与按原票撤回。"""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QInputDevice, QPointingDevice, QStandardItemModel
from PySide6.QtWidgets import QApplication, QDial

from .position_store import workspace
from .slot_probe import (_PHASE, _START, _Slot, _check, _environment, _host, _image, _primary, _rows,
                         _schedules, _solo, _state)


def _reader(owner):
    """独立读回测试作品，不复用编辑端的公开读接口。"""
    path = Path(owner._db.execute("PRAGMA database_list").fetchone()[2])
    _check(path.parent == Path(__file__).resolve().parents[2] / "build" / "tmp", "非本地测试作品")
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0, isolation_level=None)


def _link(peer, reader, fail):
    """仅在自建测试作品安装固定联动。失败组先改主端所在行，再让当前语句报错。"""
    inside = []

    def witness(target, other):
        """记录写入端已出现的联动和另一条只读连接此刻看到的实际内容。"""
        outside = reader.execute("SELECT x FROM nodes ORDER BY id").fetchall()
        inside.append((target, other, tuple(row[0] for row in outside)))
        return 1

    peer._db.create_function("witness", 2, witness)
    peer._db.execute("CREATE TEMP TRIGGER coupled AFTER UPDATE ON main.nodes WHEN NEW.id=1 BEGIN "
                     "UPDATE nodes SET x=x+512,version=version+1 WHERE id=0; "
                     "SELECT witness(NEW.x,(SELECT x FROM nodes WHERE id=0)); "
                     + ("SELECT RAISE(FAIL,'fixture'); " if fail else "") + "END")
    return inside


def _trial(order, device, solo, later, mode, detail):
    """每次新建一份作品。主端模型保留自己的预览，第二路只写私有模型。"""
    with workspace([(x, 0) for x in _START]) as ports, closing(_reader(ports[0])) as reader, _host(QDial) as host:
        owner, peer = ports
        w, model, delegate, audit = host
        draft = QStandardItemModel(2, 1)
        slot = _Slot(w, draft, delegate, device, blocked=True)
        tick, tickets = [0, 0], [None, None]
        expected, versions = list(_START), [0, 0]
        visible = (_START[0], _START[0], False)
        trace, inside = [], []
        cancelled = False

        def observe(label, *, refresh=False):
            """每帧独立核对两端和磁盘中的实际位置与版本，决定主端何时可见第二路。"""
            rows = reader.execute("SELECT id,x,y,version FROM nodes ORDER BY id").fetchall()
            _check(rows == [(i, expected[i], 0, versions[i]) for i in (0, 1)]
                   and owner.state() == peer.state() == (tuple((x, 0) for x in expected), tuple(versions))
                   and all(not port._db.in_transaction for port in ports), f"作品发布时机或影响范围错误 {label}")
            if refresh:
                ns = len(audit.signals)
                model.setData(model.index(1, 0), int(rows[1][1]), Qt.EditRole)
                _check(len(audit.signals) == ns, "发布次端模型时泄露控件信号")
            _check(_state(w) == visible and _rows(model) == (visible[0], expected[1]),
                   f"主端看到未发布值或旋钮状态丢失 {label}")
            if detail:
                trace.append(dict(step=label, work=rows, primary=_rows(model), draft=_rows(draft)[1]))

        def changed(index, value):
            """仅更新验收端的预期，绝不用于原生工具输入。"""
            expected[index] = value
            versions[index] += 1

        def same_object():
            """主端在自己的第一笔完成后修改第二路目标，可选改回原值形成版本往返。"""
            ticket = owner.prepare(1)
            _check(ticket and owner.preview(ticket, 913, 0) and owner.commit(ticket) == "committed",
                   "主端同对象修改失败")
            changed(1, 913)
            observe("sameObject", refresh=True)
            if mode == "restored":
                _check(owner.undo_last(expected=ticket) == "committed", "同对象改回失败")
                changed(1, _START[1])
                observe("restored", refresh=True)

        def primary(path, n, ticket):
            """每帧从真实窗口进入。只接收本端模型实测值作为位置预览。"""
            point, (reference, signals, events) = path[0][n], path[1][n]
            ns, ne = len(audit.signals), len(audit.events)
            actual = _primary(w, model, delegate, 0, _PHASE[n], point)
            _check(actual == reference and audit.signals[ns:] == signals and audit.events[ne:] == events,
                   "主端原生状态、信号或收件发生偏移")
            _check(owner.preview(ticket, _rows(model)[0], 0), "主端预览失败")
            return reference

        observe("start")
        for actor in order:
            i = int(actor == "b")
            n = tick[i]
            tick[i] += 1
            phase, point = _PHASE[n], solo[i][0][n]
            if n == 0:
                tickets[i] = ports[i].prepare(i)
                _check(tickets[i], "无法建立独立草稿")
                if i:
                    draft.setData(draft.index(1, 0), int(peer.snapshot()[1][0]), Qt.EditRole)
            ticket = tickets[i]
            ns, ne, nc = len(audit.signals), len(audit.events), len(audit.changes)
            if i:
                previous, image = _environment(), _image(w)
                draft.setData(draft.index(0, 0), w.value(), Qt.EditRole)
                actual = slot.post(phase, point)
                QApplication.processEvents()
                _check(_environment() == previous and _image(w) == image and ns == len(audit.signals)
                       and ne == len(audit.events) and nc == len(audit.changes), "次端预览泄露给主端")
                if cancelled:
                    _check(actual is None and not peer.preview(ticket, 0, 0), "旧帧恢复了已取消的操作")
                else:
                    _check(actual == solo[1][1][n][0] and _rows(draft)[1] == actual[0], "原生次端轨迹偏移")
                    _check(peer.preview(ticket, _rows(draft)[1], 0), "次端预览失败")
            else:
                visible = primary(solo[0], n, ticket)
            observe(actor + phase)
            if detail:
                trace[-1].update(signals=audit.signals[ns:], events=audit.events[ne:], down=w.isSliderDown())
            if i and mode == tick[1]:
                slot.cancel()
                _check(peer.cancel(ticket), "次端未丢弃草稿")
                cancelled = True
                draft.setData(draft.index(1, 0), None, Qt.EditRole)
                observe("cancel")
            if phase != "up":
                continue
            if i and mode in ("conflict", "restored"):
                same_object()
            if i and mode in ("linked", "failed"):
                inside = _link(peer, reader, mode == "failed")
            status = ports[i].commit(ticket)
            if i:
                draft.setData(draft.index(1, 0), None, Qt.EditRole)
            if i and mode in ("linked", "failed"):
                _check(inside == [(solo[1][1][-1][0][0], expected[0] + 512, tuple(expected))], "联动反例未成立")
            want = "committed"
            if i:
                if cancelled:
                    want = "blocked"
                elif mode in ("conflict", "restored"):
                    want = "conflict"
                elif mode in ("linked", "failed"):
                    want = "rolled_back"
            _check(status == want and ports[i].commit(ticket) == "blocked", "发布或一次性票据异常")
            if status == "committed":
                changed(i, solo[i][1][-1][0][0])
            observe(actor + status, refresh=bool(i))

        if mode == "later":
            second = owner.prepare(0)
            for n in range(len(_PHASE)):
                visible = primary(later, n, second)
                observe("again")
            _check(owner.commit(second) == "committed" and owner.undo_last(expected=tickets[0]) == "blocked",
                   "用户后续编辑被旧票撤回")
            changed(0, later[1][-1][0][0])
            observe("later")
        if mode == "undo_conflict":
            same_object()
        if mode == "undo_linked":
            inside = _link(peer, reader, False)

        if mode == "normal":
            undo = [int(order[0] == "b"), int(order[0] == "a")]
        else:
            undo = [1]
        for i in undo:
            port = ports[i]
            _check(port.undo_last(expected=tickets[1 - i]) == "blocked", "接受了另一端的票据")
            result = port.undo_last(expected=tickets[i])
            if mode == "undo_linked":
                _check(inside == [(_START[1], expected[0] + 512, tuple(expected))], "逆向联动反例未成立")
            want = {"normal": "committed", "later": "committed",
                    "undo_conflict": "conflict", "undo_linked": "rolled_back"}.get(mode, "blocked")
            _check(result == want and port.undo_last(expected=tickets[i]) == "blocked", "独立撤回异常")
            if result == "committed":
                changed(i, _START[i])
                if not i:
                    model.setData(model.index(0, 0), int(owner.snapshot()[0][0]), Qt.EditRole)
                    delegate.setEditorData(w, model.index(0, 0))
                    visible = (_START[0], _START[0], False)
            observe(f"undo{i}{result}", refresh=True)
        _check(slot.closed and slot.post("up", solo[1][0][-1]) is None and not QApplication.mouseButtons(),
               "旧操作未退出")
        return dict(order=order, mode=mode, undo=undo, trace=trace, inside=inside)


def main():
    """只在本项目独立离屏进程运行，所有 GUI 事件都在自建窗口内部。"""
    required = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                    QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")
    _check(QApplication.instance() is None and all(os.environ.get(k) == v for k, v in required.items()),
           "请使用专用软件离屏进程")
    app = QApplication([])
    _check(app.platformName() == "offscreen", "未启用离屏后端")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    device = QPointingDevice("peer", 8374, QInputDevice.Mouse, QPointingDevice.Generic, QInputDevice.Position,
                             1, 3, "peer", parent=app)
    solo = [_solo(QDial, 1, i) for i in (0, 1)]
    later = _solo(QDial, 0, 0)
    _check(later[1][-1][0] != solo[0][1][-1][0], "用户后续轨迹应产生新结果")
    counts, samples = Counter(), []
    for order in _schedules():
        for mode in ("normal", "later", 1, 2, 3, 4, 5):
            record = _trial(order, device, solo, later, mode, order in ("aabbabbbaa", "bbaabaaabb"))
            counts[str(mode)] += 1
            if record["trace"]:
                samples.append(record)
    _check(len(counts) == 7 and set(counts.values()) == {250}, "顺序覆盖不全")
    for mode in ("conflict", "restored", "linked", "failed", "undo_conflict", "undo_linked"):
        order = "aabbaaabbb" if mode in ("conflict", "restored") else "aabbabbbaa"
        samples.append(_trial(order, device, solo, later, mode, True))
    _check(not app.allWindows() and not app.mouseButtons(), "测试窗口或按键残留")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), sqlite=sqlite3.sqlite_version,
                          passed=dict(counts), samples=samples), allow_nan=False))


if __name__ == "__main__":
    main()
