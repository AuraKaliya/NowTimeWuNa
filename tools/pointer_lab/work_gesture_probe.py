"""将两个独立原生工具的预演结果发布到一份合成作品。在原端持续按住时核实跨表回滚与接管。"""

from contextlib import closing, contextmanager
import json
import os
import sqlite3

from PySide6.QtCore import Qt, qVersion
from PySide6.QtWidgets import QApplication, QSlider, QDial, QScrollBar

from .async_tool_probe import _Log, _pool
from .form_context_probe import _form, _path, _primary, _PHASES
from .native_slot import _check, _state
from .slot_probe import _environment
from .tool_process import _ENV
from .work_tx import Patch, synthetic_work


@contextmanager
def _panel(kind, swap):
    """仅在自建离屏窗内使用三个原生控件。第三个控件也是可独立操作的真实工具。"""
    with _form(QSlider, kind, swap) as (root, left, right, bottom):
        bottom.setOrientation(Qt.Horizontal)
        bottom.resize(360, 42)
        bottom.setRange(-200, 1200)
        bottom.setValue(332)
        QApplication.processEvents()
        yield root, (left, right, bottom)


def _single(kind, swap):
    """只在验收端逐个生成原生单路基准。不将输出值传给工具或事务执行器。"""
    result = []
    for index, direction in enumerate((1, -1, 1)):
        with _panel(kind, swap) as (_, tools):
            w = tools[index]
            path = _path(w, direction)
            result.append([_primary(w, phase, point) for phase, point in zip(_PHASES, path, strict=True)])
    return result


def _read(path):
    """新开只读连接，在同一快照比较主端字段、两个目标和无关的第三张表。"""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
        db.execute("BEGIN")
        return db.execute("SELECT a.u,a.v,b.v,c.v FROM a,b,c").fetchone()


def _trial(pool, kind, swap, case):
    """两次预演均不改作品。原端提交和独立验收跨越发布、逆向写入和冲突。"""
    with _panel(kind, swap) as (root, tools), synthetic_work() as work:
        main, *agents = tools
        db = work.host
        db.executescript("""
            CREATE TABLE a(k INTEGER PRIMARY KEY,u INTEGER,v INTEGER);
            CREATE TABLE b(k INTEGER PRIMARY KEY,v INTEGER CHECK(v<=1200));
            CREATE TABLE c(k INTEGER PRIMARY KEY,v INTEGER);
            INSERT INTO a VALUES(3,236,829);
            INSERT INTO b VALUES(-5,332);
            INSERT INTO c VALUES(23,293);
        """)
        if case == "linked":
            db.execute("CREATE TRIGGER linked AFTER UPDATE OF v ON b BEGIN UPDATE c SET v=42; END")
        original = _read(work.path)
        # 由宿主夹具在按下前授予两格及其范围。预演结果无权指定列、主键或扩展范围。
        allowed = tuple((item, cell, item.minimum(), item.maximum()) for item, cell in zip(
            agents, (("a", 3, "v", original[1]), ("b", -5, "v", original[2])), strict=True))
        seal = work.stamp()
        primary = _path(main, 1)
        owner = [_primary(main, "down", primary[0])]
        held = _environment()
        logs, snapshots, receipts = [], [], []
        try:
            for index, item in enumerate(agents):
                points = [item.mapFrom(root, p) for p in _path(item, (-1, 1)[index])]
                session = _Log(pool, item, points[0])
                for pt in points[1:-1]:
                    _check(pool.move(session.ticket, pt), "移动未受理")
                _check(pool.finish(session.ticket, points[-1]), "释放未受理")
                owner.append(_primary(main, "move", primary[index+1]))
                session.until("up")
                logs.append(session.values)
                _check(held == _environment() and main.isSliderDown(), "原端被打断")
                _check(_read(work.path) == original and work.stamp() == seal, "预演期间来源变化")
                _check(tuple(w.value() for w in agents) == original[1:3], "预演越界")
            # 夹具预先授权此文件的两个确切位置和控件范围。只在控件身份、原值、版本
            # 仍成立时将本次实际释放值收窄为一次性提案。单路基准在事务完成后才生成。
            values = tuple(v[-1] for v in logs)
            narrowed = []
            for item, (owner_tool, cell, low, high), value in zip(agents, allowed, values, strict=True):
                _check(item is owner_tool and item.value() == cell[-1] and low <= value <= high, "目标或范围变化")
                narrowed.append(Patch(*cell, value))
            proposal = (Patch("a", 3, "v", original[1], values[0]), Patch("b", -5, "v", original[2], values[1]))
            ticket = work.prepare(tuple(narrowed), proposal)
            db.execute("UPDATE a SET u=? WHERE k=3", (main.value(),))
            ticket.observe()
            if case == "takeover":
                db.execute("UPDATE b SET v=887 WHERE k=-5")
            result = ticket.publish()
            receipts.append((result.state, result.reason, result.attempts))
            snapshots.append(_read(work.path))
            _check(_environment() == held and _state(main) == owner[-1], "发布干扰输入")
            expected = (main.value(), 829, 887 if case == "takeover" else 332, 293)
            if case in ("linked", "takeover"):
                _check(result.state == "refused" and not result.attempts and result.undo is None
                       and snapshots[-1] == expected, "部分写入或错误拒绝")
            else:
                _check(result.state == "verified" and snapshots[-1] == (main.value(), *values, 293),
                       "两格没有一起生效")
            owner.append(_primary(main, "move", primary[3]))
            db.execute("UPDATE a SET u=? WHERE k=3", (main.value(),))
            if result.undo:
                undo = result.undo
                undo.observe()
                if case == "late":
                    db.execute("UPDATE a SET v=965 WHERE k=3")
                r = undo.publish()
                receipts.append((r.state, r.reason, r.attempts))
                if case == "late":
                    _check(r.state == "refused" and not r.attempts, "过期逆向写未停止")
                    expected = (main.value(), 965, values[1], 293)
                else:
                    _check(r.state == "verified" and r.attempts == 2, "未撤回整笔")
                    expected = (main.value(), *original[1:])
            else:
                expected = (main.value(), *expected[1:])
            snapshots.append(_read(work.path))
            _check(snapshots[-1] == expected and _environment() == held and main.isSliderDown(),
                   "用户结果或工具持有被改变")
        finally:
            owner.append(_primary(main, "up", primary[-1]))
        _check(not QApplication.mouseButtons(), "原端未释放")
        db.execute("UPDATE a SET u=? WHERE k=3", (main.value(),))
        snapshots.append(_read(work.path))
        _check(snapshots[-1] == (main.value(), *expected[1:]), "原端释放值未保留")
        return dict(case=case, tool=kind.__name__, swapped=swap, owner=owner, previews=logs,
                    receipts=receipts, snapshots=snapshots)


def run():
    """只有真实原端轨迹及两份独立预演都与单路一致，才能计入事务对照。"""
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in _ENV.items()), "需要离屏环境")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "禁止桌面测试")
    results = []
    with _pool() as pool:
        for kind in (QSlider, QDial, QScrollBar):
            for swap in (False, True):
                trials = [_trial(pool, kind, swap, c) for c in ("revert", "linked", "takeover", "late")]
                user, *refs = _single(kind, swap)
                for trial in trials:
                    _check(trial["owner"] == user, "原端轨迹不一致")
                    _check(trial["previews"] == [[s[0] for s in ref] for ref in refs], "预演失真")
                results.extend(trials)
    return dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                trials=results)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
