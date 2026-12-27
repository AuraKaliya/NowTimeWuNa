"""无界面 SQLite 原子发布试验。只用合成作品和独立读者核对结果。"""

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import replace
import json
from random import Random
import sqlite3
from unittest.mock import patch

from .work_tx import Patch, Refused, synthetic_work


def _check(condition, detail):
    """失败立即停止，禁用断言时仍保持判据。"""
    if not condition:
        raise AssertionError(detail)


@contextmanager
def _sample(mode):
    """另表与待编辑值独立。末表最后一格故意保留唯一冲突及约束反例。"""
    with synthetic_work() as w:
        db = w.host
        _check(db.execute(f"PRAGMA journal_mode={mode}").fetchone()[0] == mode, "journal")
        db.executescript("""
            CREATE TABLE base(k INTEGER PRIMARY KEY, v INTEGER, sibling INTEGER);
            CREATE TABLE other(k INTEGER PRIMARY KEY, v INTEGER);
            CREATE TABLE child(k INTEGER PRIMARY KEY, v INTEGER UNIQUE ON CONFLICT REPLACE CHECK(v>0));
            INSERT INTO base VALUES(-7,680,50),(44,680,11);
            INSERT INTO other VALUES(2,293);
            INSERT INTO child VALUES(9,88),(15,42);
        """)
        yield w, (Patch("child", 9, "v", 88, 101), Patch("base", -7, "v", 680, 430))


def _truth(path):
    """从新只读连接核实全部三张表，期待值不通过执行模块产生。"""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=0)) as native:
        native.execute("BEGIN")
        return tuple(tuple(native.execute("SELECT * FROM " + t + " ORDER BY k"))
                     for t in ("base", "other", "child"))


def _refused(call, reason):
    """确认没有取得新票或复用已消费的旧票。"""
    try:
        call()
    except Refused as exc:
        _check(str(exc) == reason, (exc, reason))
        return
    raise AssertionError(reason)


def _outcome(r):
    """原始尝试次数独立于最后结果，保留涉及非目标表的引擎通知。"""
    return {"state": r.state, "reason": r.reason, "attempts": r.attempts, "effects": r.effects}


def _expect(w, ticket, state, reason, attempts=0):
    """拒绝与事务回滚都必须保留发令瞬间完整的作品。"""
    before, count = _truth(w.path), w.writer.total_changes
    result = ticket.publish()
    _check((result.state, result.reason, result.attempts) == (state, reason, attempts), result)
    _check(before == _truth(w.path) and result.undo is None and not w.writer.in_transaction, result)
    _check(w.writer.total_changes == count+(1 if state == "rolled_back" else 0), "unexpected steps")
    _refused(ticket.publish, "spent")
    return _outcome(result)


def _controls(mode):
    """对照未经保护的真实联动，复验写前、提交中和撤回前不同故障。"""
    with _sample(mode) as (w, pair):
        w.host.executescript("""
            CREATE TRIGGER linked AFTER UPDATE OF v ON base WHEN NEW.v=430
            BEGIN UPDATE other SET v=455 WHERE k=2; END;
        """)
        rows = [_truth(w.path)]
        for value in (430, 680):
            w.host.execute("UPDATE base SET v=? WHERE k=-7", (value,))
            rows.append(_truth(w.path))
        values = [(x[0][0][1], x[1][0][1]) for x in rows]
        _check(values == [(680, 293), (430, 455), (680, 455)], values)
        w.host.execute("UPDATE other SET v=293 WHERE k=2")
        result = _expect(w, w.prepare(pair, pair), "refused", "indirect")
        _check((sqlite3.SQLITE_UPDATE, "main", "other", "v", "linked") in result["effects"], result)
        yield "conditional_trigger", {**result, "unprotected": values}

    with _sample(mode) as (w, pair):
        w.host.executescript("""
            CREATE TABLE related(k INTEGER PRIMARY KEY, fk INTEGER REFERENCES child(v) ON UPDATE CASCADE);
            INSERT INTO related VALUES(11,88);
        """)
        result = _expect(w, w.prepare(pair, pair), "refused", "indirect")
        _check((sqlite3.SQLITE_UPDATE, "main", "related", "fk", None) in result["effects"], result)
        _check(w.host.execute("SELECT * FROM related").fetchall() == [(11, 88)], "cascade")
        yield "anonymous_cascade", result

    with _sample(mode) as (w, pair):
        w.host.execute("CREATE TRIGGER echo AFTER UPDATE OF v ON base BEGIN UPDATE base SET v=NEW.v; END")
        yield "same_column", _expect(w, w.prepare(pair, pair), "refused", "indirect")

    for name, sql, reason in (
        ("private_trigger", "CREATE TEMP TRIGGER t AFTER UPDATE ON main.base BEGIN UPDATE other SET v=7; END", "namespace"),
        ("read_only", "PRAGMA query_only=ON", "storage"),
        ("ignored_check", "PRAGMA ignore_check_constraints=ON", "storage"),
        ("no_journal", "PRAGMA journal_mode=OFF", "storage"),
        ("attached", "ATTACH ':memory:' AS tmp2", "namespace"),
        ("late_trigger", "CREATE TRIGGER t AFTER UPDATE ON base BEGIN UPDATE other SET v=7; END", "structure"),
        ("user_target", "UPDATE base SET v=431 WHERE k=-7", "takeover"),
        ("no_observable_change", "UPDATE base SET v=v WHERE k=-7", "history"),
        ("transaction", "BEGIN IMMEDIATE", "user_active"),
    ):
        # 活跃 WAL 连接会直接阻止切换为 OFF。只在实际切换成功的模式验这个反例。
        if name == "no_journal" and mode == "wal":
            continue
        with _sample(mode) as (w, pair):
            t = w.prepare(pair, pair)
            w.host.execute(sql)
            yield name, _expect(w, t, "refused", reason)
            if name == "transaction":
                _check(w.host.in_transaction, "user transaction lost")
                w.host.rollback()

    with _sample(mode) as (w, pair):
        w.host.execute("CREATE TRIGGER unrelated AFTER UPDATE OF sibling ON base BEGIN UPDATE other SET v=7; END")
        t = w.prepare(pair, pair)
        result = t.publish()
        _check(result.state == "verified" and _truth(w.path) ==
               (((-7, 430, 50), (44, 680, 11)), ((2, 293),), ((9, 101), (15, 42))), "scope too broad")
        yield "unrelated_trigger", _outcome(result)

    for value, reason in ((42, "SQLITE_CONSTRAINT_UNIQUE"), (-55, "SQLITE_CONSTRAINT_CHECK")):
        with _sample(mode) as (w, pair):
            # 单格写入成功后，另一表的第二格因约束失败。
            p = (pair[1], replace(pair[0], after=value))
            yield reason, _expect(w, w.prepare(p, p), "rolled_back", reason, attempts=2)

    for reverse in (False, True):
        with _sample(mode) as (w, pair):
            t = w.prepare(pair, pair)
            if reverse:
                t = t.publish().undo
            w.host.execute("UPDATE base SET v=901 WHERE k=-7")
            w.host.execute("UPDATE base SET v=? WHERE k=-7", (430 if reverse else 680,))
            w.host.execute("UPDATE other SET v=33 WHERE k=2")
            yield "undo_aba" if reverse else "publish_aba", _expect(w, t, "refused", "history")

    for prior_key in (-7, 44):
        with _sample(mode) as (w, pair):
            w.host.execute("INSERT OR REPLACE INTO base VALUES(?,680,30)", (prior_key,))
            t = w.prepare(pair, pair)
            w.host.execute("INSERT OR REPLACE INTO base VALUES(-7,680,31)")
            yield f"replace_{prior_key}", _expect(w, t, "refused", "row_identity")

    with _sample(mode) as (w, pair):
        w.host.executescript("""
            CREATE TRIGGER hidden BEFORE UPDATE OF sibling ON base
            BEGIN INSERT OR REPLACE INTO base VALUES(-7,680,33); SELECT RAISE(IGNORE); END;
        """)
        t = w.prepare(pair, pair)
        w.host.execute("UPDATE base SET sibling=33 WHERE k=-7")
        yield "trigger_replace", _expect(w, t, "refused", "row_identity")

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        previous = w.host
        with closing(sqlite3.connect(w.path, timeout=0)) as replacement:
            w.host = replacement
            yield "reopen", _expect(w, t, "refused", "connection")
            w.host = previous

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair).publish().undo
        w.host.execute("UPDATE child SET v=77 WHERE k=9")
        yield "undo_takeover", _expect(w, t, "refused", "takeover")

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        with closing(sqlite3.connect(w.path, isolation_level=None, timeout=0)) as third:
            third.execute("BEGIN IMMEDIATE")
            yield "user_holds_lock", _expect(w, t, "refused", "SQLITE_BUSY")
            _check(third.in_transaction, "external lost lock")
            third.execute("UPDATE child SET v=77 WHERE k=9")
            third.commit()

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        with closing(sqlite3.connect(w.path, isolation_level=None)) as third:
            third.execute("UPDATE other SET v=12")
        yield "unobserved_connection", _expect(w, t, "refused", "history")

    with _sample(mode) as (w, pair):
        before = _truth(w.path)
        for proposal, reason in (
            ((replace(pair[0], after=102), pair[1]), "scope"),
            ((pair[0], pair[0]), "duplicate"),
            ((replace(pair[0], key=True),), "value"),
        ):
            _refused(lambda: w.prepare(pair, proposal), reason)
        t = w.prepare(pair, pair)
        t.cancel()
        _refused(t.publish, "spent")
        _check(before == _truth(w.path), "authority")
        yield "authorization", {"state": "cancelled"}

    for name in ("open_reader", "cursor_reader"):
        with _sample(mode) as (w, pair):
            t = w.prepare(pair, pair)
            origin = w.host if name == "open_reader" else w.host.cursor()
            with closing(origin.execute("SELECT * FROM base ORDER BY k")) as cursor:
                _check(cursor.fetchone() == (-7, 680, 50) and not w.host.in_transaction, "reader setup")
                _refused(lambda: w.prepare(pair, pair), "reader")
                result = _expect(w, t, "refused", "reader")
                _check(cursor.fetchall() == [(44, 680, 11)], "reader consumed")
                # 旧票已经失效，另取新票可继续；仍然存活的游标已被用户读完。
                _refused(t.publish, "spent")
                fresh = w.prepare(pair, pair).publish()
                _check(fresh.state == "verified" and fresh.undo.publish().state == "verified", "reader retry")
            yield name, {**result, "reader": 680, "stored": _truth(w.path)}

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        t.cancel()
        with closing(w.host.cursor()) as cursor:
            cursor.execute("SELECT v FROM base")
            _check(cursor.fetchmany(1) == [(680,)], "fetchmany")
            _refused(lambda: w.prepare(pair, pair), "reader")
            _refused(t.publish, "spent")
            _check(list(cursor) == [(680,)], "iteration")
            w.prepare(pair, pair).cancel()
            cursor.execute("SELECT * FROM other")
            cursor.execute("SELECT 1")
            _check(cursor.fetchone() == (1,) and cursor.fetchone() is None, "reused")
            w.prepare(pair, pair).cancel()
            cursor.execute("SELECT * FROM other")
        result = w.prepare(pair, pair).publish()
        _check(result.state == "verified" and _truth(w.path)[0][0][1] == 430, "cursor release")
        yield "closed_reader", _outcome(result)

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair).publish().undo
        with closing(w.host.execute("SELECT * FROM other")) as cursor:
            result = _expect(w, t, "refused", "reader")
            _check(cursor.fetchall() == [(2, 293)], "undo consumed")
        yield "undo_reader", result

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        with closing(w.host.execute("SELECT v FROM base")) as cursor:
            _refused(t.observe, "reader")
            _check(cursor.fetchall() == [(680,), (680,)], "observe consumed")
        _refused(t.publish, "spent")
        t = w.prepare(pair, pair)
        w.host.execute("SELECT v FROM base").fetchone()
        result = t.publish()
        _check(result.state == "verified", "weak lifetime")
        yield "reader_lifetime", _outcome(result)

    for name in ("same_value_intent", "cursor_intent", "undo_intent"):
        with _sample(mode) as (w, pair):
            t = w.prepare(pair, pair)
            if name == "undo_intent":
                t = t.publish().undo
            origin = w.host.cursor() if name == "cursor_intent" else w.host
            origin.execute("UPDATE base SET sibling=51,v=v WHERE k=-7")
            result = _expect(w, t, "refused", "intent")
            expected = 430 if name == "undo_intent" else 680
            _check(_truth(w.path)[0][0] == (-7, expected, 51), "lost user update")
            yield name, result

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        # 同一授权列的另一行确有一格变化，不能仅凭列名当作碰到了目标。
        w.host.execute("UPDATE base SET v=12 WHERE k=44")
        r = t.publish()
        _check(r.state == "verified" and r.undo.publish().state == "verified"
               and _truth(w.path)[0] == ((-7, 680, 50), (44, 12, 11)), "distinct row")
        yield "other_row", _outcome(r)

    for name in ("observer_lost", "base_lost", "untracked_cursor", "custom_cursor"):
        with _sample(mode) as (w, pair):
            t = w.prepare(pair, pair)
            if name == "observer_lost":
                w.host.set_authorizer(None)
            elif name == "base_lost":
                sqlite3.Connection.set_authorizer(w.host, None)
            elif name == "custom_cursor":
                w.host.cursor(factory=sqlite3.Cursor).close()
            else:
                with closing(sqlite3.Connection.execute(w.host, "SELECT v FROM base")) as cursor:
                    _check(len(cursor.fetchall()) == 2, "bypass")
            w.host.execute("UPDATE other SET v=33")
            result = _expect(w, t, "refused", "observation")
            _check(_truth(w.path)[1] == ((2, 33),), "blocked user")
            yield name, result

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        calls = []

        def replacement(action, *_):
            """新授权器由模拟用户持有，乌娜不能抢回或覆盖。"""
            calls.append(action)
            return sqlite3.SQLITE_OK

        w.host.set_authorizer(replacement)
        result = _expect(w, t, "refused", "observation")
        w.host.execute("UPDATE other SET v=34")
        _check(sqlite3.SQLITE_UPDATE in calls and _truth(w.path)[1] == ((2, 34),), "callback lost")
        yield "observer_replaced", result

    with _sample(mode) as (w, pair):
        t = w.prepare(pair, pair)
        # 仅让落盘后的独立读者故障，不伪造数据库写入或撤回。
        with patch.object(w, "capture", side_effect=OSError):
            r = t.publish()
        _check(r.state == "uncertain" and not r.undo and _truth(w.path) ==
               (((-7, 430, 50), (44, 680, 11)), ((2, 293),), ((9, 101), (15, 42))), "misreported")
        _refused(t.publish, "spent")
        _refused(lambda: w.prepare(pair, pair), "identity")
        yield "postcommit_unavailable", _outcome(r)

    with _sample(mode) as (w, pair):
        w.host.execute("WITH RECURSIVE n(k) AS (VALUES(1000) UNION ALL SELECT k+1 FROM n WHERE k<1511)"
                       " INSERT INTO other SELECT k,k FROM n")
        _refused(lambda: w.prepare(pair, pair), "coverage")
        yield "truncation", {"state": "refused"}


def _heterogeneous(mode, seed):
    """改变表、字段、主键位置及初值。用户同一行另一格与第三表持续交错。"""
    rng = Random(seed)
    with synthetic_work() as w:
        db = w.host
        db.execute(f"PRAGMA journal_mode={mode}")
        tables = [f"表 {rng.randrange(10**8)}_{i}" for i in range(3)]
        field = f'列"{seed}'
        q = '"' + field.replace('"', '""') + '"'
        ids = rng.sample(range(-10000, 10000), 3)
        start = rng.sample(range(1000), 3)
        for i, name in enumerate(tables):
            cols = [q+" INTEGER", "peer INTEGER"]
            pos = rng.randrange(3)
            cols.insert(pos, "id INTEGER PRIMARY KEY")
            db.execute(f'CREATE TABLE "{name}" ({",".join(cols)})')
            db.execute(f'INSERT INTO "{name}" (id,{q},peer) VALUES(?,?,?)', (ids[i], start[i], 0))

        def read():
            """独立核对每张表的完整业务值，包括没有授予写权限的第三表。"""
            with closing(sqlite3.connect(w.path.as_uri()+"?mode=ro", uri=True)) as reader:
                reader.execute("BEGIN")
                return [reader.execute(f'SELECT id,{q},peer FROM "{name}"').fetchall() for name in tables]

        pair = tuple(Patch(tables[i], ids[i], field, start[i], start[i]+1000) for i in (0, 1))
        t = w.prepare(pair, pair)
        peer = [0]*3
        for j in range(2):
            for step in range(8):
                i = step % 3
                peer[i] += 1
                db.execute(f'UPDATE "{tables[i]}" SET peer=peer+1 WHERE id=?', (ids[i],))
                if step < 7:
                    t.observe()
            r = t.publish()
            _check(r.state == "verified" and r.attempts == 2, r)
            expected = [[(ids[i], start[i]+(1000 if not j and i < 2 else 0), peer[i])] for i in range(3)]
            _check(read() == expected, "lost concurrent change")
            _refused(t.publish, "spent")
            t = r.undo
        _check(t is None, "reverse replay")
        return {"seed": seed, "ids": ids, "userWrites": sum(peer), "final": read()}


def run():
    """两种日志模式分别重建作品，反例、原始失误和已验证撤回分开统计。"""
    report = {"platform": "sqlite", "sqlite": sqlite3.sqlite_version, "runs": {}}
    for mode in ("delete", "wal"):
        controls = dict(_controls(mode))
        trials = [_heterogeneous(mode, seed) for seed in range(711, 723)]
        report["runs"][mode] = {"controls": controls, "trials": trials,
                                "states": dict(Counter(r["state"] for r in controls.values())),
                                "userWrites": sum(t["userWrites"] for t in trials)}
    return report


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
