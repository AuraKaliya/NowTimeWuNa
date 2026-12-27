"""临时 SQLite 作品的独立验收。测试宿主安装固定触发器，业务端只接收对象序号和数值坐标。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from threading import Barrier, Event, get_ident

from .position_store import workspace


_START = ((18.25, -3.5), (94.0, 53.75), (-37.5, 82.0), (60.0, 105.0))
_FRAMES = 72


def _check(ok, why):
    """任一对照的原始结果不符即停止，不能把异常当作成功。"""
    if not ok:
        raise RuntimeError(why)


def _independent(path):
    """另开只读连接，直接读回实际文件里的全部行，独立于被测端的缓存与查询。"""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
        rows = db.execute("SELECT id,x,y,version FROM nodes ORDER BY id").fetchall()
        _check(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "临时作品完整性异常")
        _check([row[0] for row in rows] == list(range(len(_START))), "对象身份或数量已改变")
        return tuple((x, y) for _, x, y, _ in rows), tuple(version for _, _, _, version in rows)


@contextmanager
def _project():
    """每组建立全新磁盘作品，检查连接独立、无预设读事务、结束后没有主文件或边车残留。"""
    with workspace(_START) as (owner, peer):
        paths = [Path(p._db.execute("PRAGMA database_list").fetchone()[2]) for p in (owner, peer)]
        path = paths[0]
        _check(owner._db is not peer._db and paths[0] == paths[1] and path.is_file()
               and path.parent == Path(__file__).resolve().parents[2]/"build"/"tmp", "作品或连接不独立")
        for side in (owner, peer):
            _check(not side._db.in_transaction and side._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
                   and side._db.execute("PRAGMA busy_timeout").fetchone() == (0,), "实际日志或锁等待策略不符")
        _check(_independent(path) == (_START, (0, 0, 0, 0)), "实际初值不符")
        yield path, owner, peer
        _check(not owner._db.in_transaction and not peer._db.in_transaction
               and owner.state() == peer.state() == _independent(path), "最终读回不一致或事务未结束")
    _check(not any(Path(str(path)+extra).exists() for extra in ("", "-wal", "-shm", "-journal")),
           "临时作品尚有残留")
    _check(owner.prepare(0) is None and peer.undo_last() == "blocked", "工作区关闭后仍能发起修改")


def _arm(port, index, point):
    """只通过受限接口准备一个目标。"""
    token = port.prepare(index)
    _check(token and port.preview(token, *point), "预览失败")
    return token


def _write(port, index, point):
    """确认一次普通提交成功且旧票不能复用。"""
    token = _arm(port, index, point)
    _check(port.commit(token) == "committed" and port.commit(token) == "blocked", "一次性提交失败")


def _continuous():
    """第二路保留一笔 72 帧预览，主端在另一条线程与数据库连接中逐帧发布。"""
    with _project() as (path, owner, peer):
        barrier = Barrier(2, timeout=10)
        trace, samples = [], []
        peer._db.set_trace_callback(lambda statement: trace.append(statement.split()[0]))

        def preview():
            """本端草稿存活期间不进行读写或占用数据库锁。"""
            token = peer.prepare(1)
            _check(token and not peer._db.in_transaction, "准备操作遗留事务")
            trace.clear()
            for i in range(1, _FRAMES+1):
                _check(peer.preview(token, i+.25, -i-.5) and not peer._db.in_transaction, "预览期间持有事务")
                barrier.wait()
                barrier.wait()
            return token, get_ident()

        def user():
            """对每帧尚未发布的第二路预览，主端都实际完成自己的提交。"""
            for i in range(1, _FRAMES+1):
                barrier.wait()
                _write(owner, 0, (i*2.0, 500.0-i))
                actual = owner.state()
                _check(actual == (((i*2.0, 500.0-i), *_START[1:]), (i, 0, 0, 0)), "主端看到半笔预览")
                if i in (1, _FRAMES//2, _FRAMES):
                    _check(_independent(path) == actual, "独立读者提前看见未提交图元")
                    samples.append(dict(frame=i, preview=(i+.25, -i-.5), visible=actual))
                barrier.wait()
            return get_ident()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(preview), pool.submit(user)
            token, writer = a.result(timeout=20)
            _check(writer != b.result(timeout=20) and not trace, "不是独立线程或预览期间执行了 SQL")
        peer._db.set_trace_callback(None)
        preview_sql = list(trace)
        _check(peer.commit(token) == "committed", "其他对象的提交错误地取消了本笔")
        saved = _independent(path)
        final_owner, final_peer = (_FRAMES*2.0, 500.0-_FRAMES), (_FRAMES+.25, -_FRAMES-.5)
        _check(saved == ((final_owner, final_peer, *_START[2:]), (_FRAMES, 1, 0, 0)), "发布范围错误")
        _write(owner, 2, (10.0, 25.25))
        before_undo = _independent(path)
        _check(peer.undo_last() == "committed" and peer.undo_last() == "blocked", "独立逆向事务异常")
        restored = _independent(path)
        _check(restored == ((final_owner, _START[1], (10.0, 25.25), _START[3]), (_FRAMES, 2, 1, 0)),
               "逆向更新越过本路目标")
        return dict(frames=_FRAMES, threads=2, previewSQL=preview_sql, samples=samples,
                    published=saved, beforeUndo=before_undo, afterUndo=restored)


def _conflict(mode):
    """同对象主端优先、改后还原、撤回过期与取消均不能覆盖外部已经提交的状态。"""
    with _project() as (path, owner, peer):
        undo = mode.startswith("undo")
        if undo:
            _write(peer, 1, (8.0, -2.75))
        else:
            token = _arm(peer, 1, (8.0, -2.75))
        baseline = _independent(path)
        _write(owner, 1, (190.5, -107.75))
        if mode.endswith("restore"):
            _check(owner.undo_last() == "committed", "未产生实际位置往返")
        before = _independent(path)
        _check((before[0] == baseline[0]) == mode.endswith("restore")
               and before[1][1] > baseline[1][1], "版本对照未形成")
        if mode == "cancel":
            _check(peer.cancel(token) and not peer.cancel(token) and peer.commit(token) == "blocked", "取消未结清")
            status = "cancelled"
        else:
            status = peer.undo_last() if undo else peer.commit(token)
            _check(status == "conflict" and (peer.undo_last() if undo else peer.commit(token)) == "blocked",
                   "旧版本被接受或失效票仍能操作")
        after = _independent(path)
        _check(before == after, "主端的实际提交被覆盖")
        return dict(mode=mode, status=status, baseline=baseline, before=before, after=after)


def _guards():
    """跨端凭据、旧票、错误参数、无变化及待撤回资格的边界。"""
    with _project() as (path, owner, peer):
        for index in (-1, 4, False, 1.0, "1", None):
            _check(peer.prepare(index) is None, "接受了无效对象")
        _write(peer, 1, (15, 21))
        first = peer.prepare(2)
        _check(first and peer.undo_last() == "blocked" and not peer.prepare(1), "活跃预览被覆盖")
        for x in (True, "9", None, 2**60+1, 10**600, float("nan"), float("inf")):
            _check(not peer.preview(first, x, 12), "无效数值进入草稿")
        _check(owner.commit(first) == "blocked" and not owner.cancel(first)
               and peer.commit(first) == "unchanged", "无变化发布错误")
        next_token = _arm(peer, 2, (99, 108))
        _check(not peer.cancel(first) and not peer.preview(first, 1, 1)
               and peer.commit(first) == "blocked" and peer.cancel(next_token), "旧票触及下一笔")
        _check(peer.undo_last() == "committed", "无变化或取消意外删除了最近一笔资格")
        recovered = _independent(path)
        _check(recovered == (_START, (0, 2, 0, 0)), "参数检查或撤回有额外影响")
        _write(peer, 0, (55, 62))
        _write(peer, 1, (67, 74))
        _check(peer.undo_last() == "committed" and peer.undo_last() == "blocked", "误回退更早一笔")
        last = _independent(path)
        _check(last == (((55.0, 62.0), *_START[1:]), (1, 4, 0, 0)), "最近一笔边界错误")
        return dict(afterNoop=recovered, lastOnly=last)


def _reused(index):
    """同一个编辑端被另一手势复用时，旧调用者不能撤回新手势，尤其不能改到用户当前持有的对象。"""
    with _project() as (path, owner, peer):
        earlier = _arm(peer, 1, (15, 21))
        _check(peer.commit(earlier) == "committed", "第一笔未发布")
        original = _independent(path)
        later = _arm(peer, index, (66, 77))
        _check(peer.commit(later) == "committed", "后续手势未发布")
        before = _independent(path)
        active = _arm(owner, index, (87, 65))
        attempts = {}
        for key, invalid in (("stale", earlier), ("null", None), ("other", active), ("unknown", object())):
            attempts[key] = peer.undo_last(expected=invalid)
            _check(attempts[key] == "blocked" and _independent(path) == before,
                   "原始票不匹配时误撤了后续手势")
        if index == 0:
            _check(owner.commit(active) == "committed", "旧调用者破坏主端正在进行的手势")
            expected, status = _independent(path), "conflict"
            _check(expected == (((87, 65), (15, 21), *_START[2:]), (2, 1, 0, 0)), "主端实际结果不符")
        else:
            _check(owner.cancel(active), "主端草稿错误退出")
            expected, status = (original[0], (0, 3, 0, 0)), "committed"
        decision = peer.undo_last(expected=later)
        result = _independent(path)
        _check(decision == status and result == expected
               and peer.undo_last(expected=later) == "blocked", "正确提交身份未能通过版本约束独立撤回")
        return dict(index=index, before=before, attempts=attempts, current=decision, after=result)


# 只属于独立验收夹具。固定触发器在原生事务里调用只读采样函数，后者不接受任何命令。
_TRIGGERS = {
    "normal": "",
    "linked": "UPDATE nodes SET x=x+512,version=version+1 WHERE id=0;",
    "transient": "UPDATE nodes SET x=x+512 WHERE id=0; UPDATE nodes SET x=x-512 WHERE id=0;",
    "target": "UPDATE nodes SET y=y-4 WHERE id=1;",
    "deleted": "DELETE FROM nodes WHERE id=3;",
    "fail": "UPDATE nodes SET x=x+512 WHERE id=0;",
    "undo_linked": "UPDATE nodes SET x=x+512,version=version+1 WHERE id=0;",
}


def _during(mode):
    """在提交语句尚未返回时冻结测试触发器，另外两条连接读回，再释放并检查实际结果。"""
    with _project() as (path, owner, peer):
        reversing = mode == "undo_linked"
        if reversing:
            _write(peer, 1, (41.75, 77.5))
        else:
            token = _arm(peer, 1, (41.75, 77.5))
        _write(owner, 0, (20, 30))
        before = _independent(path)
        entered, resume = Event(), Event()
        in_writer = []

        def inspect(x, y, owner_x, count):
            """取值由 SQL 在写连接内部算出。只提供观测，不改变数据库或决定通过条件。"""
            in_writer.append((x, y, owner_x, count))
            entered.set()
            _check(resume.wait(10), "采样未按时解除")
            return 1

        db = peer._db
        db.create_function("sample_inside", 4, inspect)
        failure = "SELECT RAISE(FAIL,'fixture');" if mode == "fail" else ""
        db.execute("CREATE TEMP TRIGGER probe AFTER UPDATE OF x ON main.nodes WHEN NEW.id=1 BEGIN "
                   + _TRIGGERS[mode] +
                   " SELECT sample_inside(x,y,(SELECT x FROM nodes WHERE id=0),(SELECT count(*) FROM nodes)) "
                   "FROM nodes WHERE id=1; " + failure + " END")
        writes = db.total_changes
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(peer.undo_last) if reversing else pool.submit(peer.commit, token)
            try:
                _check(entered.wait(5) and not task.done(), "没有在同步写入过程中采样")
                visible = owner.state()
                fresh = _independent(path)
                _check(before == visible == fresh, "任一独立读者提前看到了修改")
                contender = _arm(owner, 2, (80, 19))
                busy = owner.commit(contender)
                _check(busy == "busy" and owner.commit(contender) == "blocked" and not task.done(),
                       "短写事务竞争未被准确报告")
            finally:
                resume.set()
            status = task.result(timeout=10)
        changes = db.total_changes - writes
        actual = _independent(path)
        target = _START[1] if reversing else (41.75, 77.5)
        changed_x = 532.0 if mode in ("linked", "fail", "undo_linked") else 20.0
        _check(in_writer == [(target[0], target[1]-(4 if mode == "target" else 0), changed_x,
                              3 if mode == "deleted" else 4)], "未实际触发预期的内部效果")
        if mode == "normal":
            _check(status == "committed" and changes == 1 and actual ==
                   (((20.0, 30.0), target, *_START[2:]), (1, 1, 0, 0)), "无联动的提交未正确发布")
        else:
            _check(status == "rolled_back" and actual == before, "未完全回滚目标或联动修改")
            if mode == "transient":
                _check(changes == 3, "未出现改后还原的联动")
        if reversing:
            _check(peer.undo_last() == "blocked", "已消费的撤回被重复执行")
        else:
            _check(peer.commit(token) == "blocked", "已消费的提交被重复执行")
        _write(owner, 2, (-20, 808))
        released = _independent(path)
        _check(released[0][2] == (-20, 808) and released[1][2] == 1, "写锁未在事务收尾后释放")
        return dict(mode=mode, before=before, inside=in_writer, ownerRead=visible, reader=fresh,
                    concurrentWrite=busy, status=status, changeCount=changes, after=actual, freshWrite=released)


def main():
    """不接收外部数据、文件名或 SQL，报告仅含本例的确定性合成数据。"""
    _check(sqlite3.threadsafety > 0, "SQLite 缺少线程支持")
    result = dict(platform="sqlite", sqlite=sqlite3.sqlite_version, journal="wal", initial=_START,
                  continuous=_continuous(), guards=_guards(), reused=[_reused(i) for i in (0, 1)],
                  conflicts=[_conflict(k) for k in ("cancel", "changed", "restore", "undo_changed", "undo_restore")],
                  triggered=[_during(k) for k in _TRIGGERS])
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
