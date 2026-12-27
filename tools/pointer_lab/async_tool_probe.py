"""专用离屏事件循环内实测，计时全部来自主机时钟，不用固定耗时或重复次数验收。"""

from contextlib import contextmanager
import ctypes
import json
import os
from statistics import median
from time import perf_counter

from PySide6.QtCore import QEventLoop, QPoint, QThread, QTimer, Qt, qVersion
from PySide6.QtWidgets import QApplication, QDial, QScrollBar, QSlider, QStyle, QStyleOptionSlider

from .async_tool import AsyncTool
from .slot_probe import _check, _host, _primary, _routes, _solo
from .tool_process import _ENV


def _wait(predicate, timeout=6000):
    """只在测试驱动中运行 Qt 事件循环，等待实际回调或资源回收。"""
    if predicate():
        return
    loop, tick, deadline = QEventLoop(), QTimer(), QTimer()
    tick.setTimerType(Qt.PreciseTimer)
    tick.timeout.connect(lambda: loop.quit() if predicate() else None)
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    deadline.start(timeout)
    tick.start(3)
    loop.exec()
    tick.stop()
    deadline.stop()
    _check(predicate(), "等待实际回调超时")


def _delay(seconds):
    """让测试窗口持续处理事件。"""
    end = perf_counter() + seconds
    _wait(lambda: perf_counter() >= end)


def _usage(pool):
    """仅打开本次调度器启动的直接子进程，读其进程级工作集和累计 CPU 时间。"""
    if os.name != "nt":
        return None
    from ctypes import wintypes as win

    class Counters(ctypes.Structure):
        _fields_ = [("cb", win.DWORD), ("faults", win.DWORD)] + [
            (key, ctypes.c_size_t) for key in ("peak", "working", "a", "b", "c", "d", "e", "f", "private")]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = win.HANDLE
    _check(pool.pid > 0, "当前没有测试子进程")
    handle = win.HANDLE(kernel.OpenProcess(0x1000, False, pool.pid))
    _check(handle.value, "无法查询本次子进程")
    try:
        info = Counters()
        info.cb = ctypes.sizeof(info)
        times = [ctypes.c_ulonglong() for _ in range(4)]
        _check(kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(info), info.cb)
               and kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)), "进程统计不可读")
        return dict(workingKiB=info.working // 1024, privateKiB=info.private // 1024,
                    cpuMs=(times[2].value + times[3].value) / 10000)
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def _pool(**options):
    """即使一个断言失败，也要等待自己的进程退出。"""
    scheduler = AsyncTool(**options)
    done = []
    scheduler.stopped.connect(lambda: done.append(True))
    try:
        yield scheduler
    finally:
        scheduler.close()
        _wait(lambda: bool(done), 9000)
        _check(done == [True] and not scheduler.pid and scheduler.stats["starts"] == scheduler.stats["exits"],
               "进程没有完全回收")


class _Log:
    """逐笔核对操作票、回调线程和实际耗时。"""

    def __init__(self, pool, w, p, **options):
        self.pool = pool
        self.events, self.values, self.times = [], [], []
        self.ok = True
        self.start = perf_counter()
        self.ticket = pool.start(w, p, self.receive, **options)
        _check(self.ticket is not None and not self.events, "受理失败或同步返回结果")

    def receive(self, ticket, event, value):
        """回调只记录，不重发或代为写入。"""
        self.ok &= ticket is self.ticket and QThread.currentThread() == QApplication.instance().thread()
        self.ok &= self.pool.active(ticket) == (event in ("down", "move", "sample"))
        self.events.append(event)
        self.values.append(value)
        self.times.append(round(1000 * (perf_counter() - self.start), 3))

    def until(self, event):
        """必须既看到回调，又确认它对应这笔操作。"""
        _wait(lambda: self.events and self.events[-1] == event)
        _check(self.ok, "回调身份、线程或终止状态错误")

    def sample(self):
        """从工作进程取当前值，不推导定时器变化。"""
        n = len(self.events)
        _check(self.pool.sample(self.ticket), "采样被拒绝")
        _wait(lambda: len(self.events) > n)
        _check(self.ok and self.events[-1] == "sample", "采样结果不符")
        return self.values[-1]


def _run(pool, w, solo, initial):
    """实际手势只用独立基准的输入，返回后再比较原生窗口结果。"""
    path, expected = solo
    log = _Log(pool, w, path[0], initial=initial)
    for xy in path[1:-1]:
        _check(pool.move(log.ticket, xy), "移动被拒绝")
    _check(pool.finish(log.ticket, path[-1]), "释放未受理")
    log.until("up")
    _check(log.values == [v[0][0] for v in expected], "单路轨迹失真")
    return log


def _latency():
    """冷启动期间原窗口继续输入。热启动、批量、空闲和重启分别取证。"""
    a, b = (_solo(QSlider, 1, i) for i in (0, 1))
    dial = _solo(QDial, 0, 1)
    with _pool(idle_ms=600) as pool:
        beat, clock = [], QTimer()
        clock.setTimerType(Qt.PreciseTimer)
        clock.timeout.connect(lambda: beat.append(perf_counter()))
        clock.start(5)
        with _host(QSlider) as (w, model, delegate, _audit):
            _check(AsyncTool.shared() is pool, "调用方未共享同一调度器")
            path = b[0]
            cold = _Log(pool, w, path[0], initial=700)
            for xy in path[1:-1]:
                _check(pool.move(cold.ticket, xy), "次端排队失败")
            _check(pool.finish(cold.ticket, path[-1]), "释放排队失败")
            owner = []
            for phase, xy in zip(("down", "move", "move", "move", "up"), a[0], strict=True):
                owner.append(_primary(w, model, delegate, 0, phase, xy))
                _delay(.009)
            cold.until("up")
            ticks = [(t - cold.start) * 1000 for t in beat if (t - cold.start) * 1000 <= cold.times[0]]
            _check(owner == [x[0] for x in a[1]] and cold.values == [x[0][0] for x in b[1]]
                   and ticks, "冷启动未保留原端活动或心跳")
            hot = [_run(pool, w, b, 700).times for _ in range(12)]
            first = pool.pid
            log = _Log(pool, w, path[0], initial=700, coalesce=True)
            for i in range(2000):
                point = path[1 + i % 2]
                _check(pool.move(log.ticket, point), "高频合并失败")
            _check(pool.sample(log.ticket) and pool.move(log.ticket, path[-2])
                   and pool.finish(log.ticket, path[-1]), "屏障后移动丢失")
            log.until("up")
            _check(log.events == ["down", "move", "sample", "move", "up"]
                   and log.values[1:] == [b[1][i][0][0] for i in (2, 2, 3, 4)]
                   and pool.stats["merged"] == 1999, "合并跨越采样或松手边界")
        with _host(QDial) as (w, *_):
            _run(pool, w, dial, 700)
        _check(pool.pid == first and pool.stats["starts"] == 1, "切换控件重复启动进程")
        usage = _usage(pool)
        _delay(.12)
        idle = _usage(pool)
        clock.stop()
        _wait(lambda: pool.stats["exits"] == 1 and not pool.pid)
        with _host(QSlider) as (w, *_):
            _run(pool, w, b, 700)
        _check(pool.stats["starts"] == 2, "未能空闲退出后按需重启")
        gaps = [y - x for x, y in zip([0] + ticks, ticks + [cold.times[0]])]
        report = dict(coldMs=cold.times, coldOwner=owner, coldTicks=len(ticks), maxGapMs=round(max(gaps), 3),
                      hotMs=hot, hotDownMedianMs=median(row[0] for row in hot),
                      hotCompleteMedianMs=median(row[-1] for row in hot), merged=pool.stats["merged"],
                      compact=log.values, working=usage, afterIdle=idle, stats=pool.stats)
    return report


def _races():
    """在释放写入管道之后立即取消，确认迟到的 up 不会被交给旧票或新票。"""
    with _pool(max_pending=8) as pool, _host(QSlider) as (w, *_):
        path = _routes(w, 1)[0]
        cold = _Log(pool, w, path[0])
        _check(pool.cancel(cold.ticket) and not pool.active(cold.ticket), "冷启动前取消没有立即失效")
        cold.until("cancelled")
        _check(not pool.stats["starts"], "已撤销的冷请求仍然启动")
        old = _Log(pool, w, path[0])
        old.until("down")
        _check(pool.start(w, path[0], old.receive) is None, "未授权抢占")
        new = _Log(pool, w, path[0], preempt=True)
        old.until("preempted")
        new.until("down")
        _check(not pool.finish(old.ticket, path[-1]) and not pool.cancel(old.ticket), "旧票触及新手势")
        handoff = []

        def sent(_):
            """实际 up 已经交给管道，此时仍允许主端取消。"""
            if pool._wire and pool._wire[:2] == (new.ticket, "up"):
                began = perf_counter()
                ok = pool.cancel(new.ticket)
                handoff.append((ok, pool.active(new.ticket), round(1000 * (perf_counter() - began), 3)))

        link = pool._proc.bytesWritten.connect(sent)
        _check(pool.finish(new.ticket, path[-1]), "无法送出松手帧")
        new.until("cancelled")
        _wait(lambda: pool.stats["late"] > 0)
        pool._proc.disconnect(link)
        _check(len(handoff) == 1 and handoff[0][:2] == (True, False) and new.events == ["down", "cancelled"],
               "取消与松手的竞态没有按票分离")
        stale = _Log(pool, w, path[0])
        stale.until("down")
        w.setValue(311)
        w.setValue(250)
        stale.until("stale")
        _check(not pool.move(stale.ticket, path[1]), "主端修改再改回后接受旧票")

        over = _Log(pool, w, path[0])
        admitted = [pool.move(over.ticket, path[1]) for _ in range(12)]
        over.until("overflow")
        _check(not all(admitted) and over.events == ["overflow"], "超出预算时私自省略中间帧")
        fresh = _Log(pool, w, path[0])
        _check(pool.move(fresh.ticket, path[1]) and pool.finish(fresh.ticket, path[1]), "新手势失败")
        fresh.until("up")
        _check(w.value() == 250 and fresh.values[-1] != w.value(), "私有手势回写主端")
        return dict(unsent=cold.events, preempted=old.events, cancelled=new.events,
                    cancelMs=handoff[0][-1], stale=stale.events, overflow=over.events,
                    recovered=fresh.values, stats=pool.stats)


def _failures():
    """故障只作用于测试池。依次丢弃通知、异常退出和超出持有期，随后分别试新票。"""
    with _pool(timeout_ms=300, lease_ms=250) as pool, _host(QSlider) as (w, *_):
        path = _routes(w, 1)[0]
        drop = _Log(pool, w, path[0])
        drop.until("down")
        pool._proc.readyReadStandardOutput.disconnect(pool._receive)
        _check(pool.finish(drop.ticket, path[-1]), "故障帧未送出")
        drop.until("timeout")
        _wait(lambda: not pool.pid)
        crash = _Log(pool, w, path[0])
        crash.until("down")
        pool._proc.kill()
        crash.until("lost")
        _wait(lambda: not pool.pid)
        abandon = _Log(pool, w, path[0])
        abandon.until("timeout")
        _check(not pool.active(abandon.ticket), "放弃的按住状态仍有效")
        retry = _Log(pool, w, path[0])
        _check(pool.finish(retry.ticket, path[1]), "新票无法结束")
        retry.until("up")
        _check(pool.stats["starts"] == 3 and w.value() == 250
               and all(not pool.finish(log.ticket, path[1]) for log in (drop, crash, abandon)),
               "故障后旧票未隔离或没有回收进程")
        return dict(noNotification=drop.events, exit=crash.events, noDriver=abandon.events,
                    nextGesture=retry.events, stats=pool.stats)


def _hold():
    """按钮自动重复不依赖消息轮询。显式请求合并时，滚动条仍然保留每次移入与移出。"""
    with _pool() as pool, _host(QScrollBar) as (w, *_):
        option = QStyleOptionSlider()
        w.initStyleOption(option)
        part = w.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarAddLine, w)
        start = part.center()
        away = QPoint(w.width() // 2, w.height() + 21)
        log = _Log(pool, w, start, coalesce=True)
        log.until("down")
        _delay(.76)
        advanced = log.sample()
        for point in (away, start, away):
            _check(pool.move(log.ticket, point), "移入移出丢失")
        _wait(lambda: log.events.count("move") == 3)
        paused = log.values[-1]
        _delay(.65)
        frozen = log.sample()
        _check(advanced > log.values[0] and paused == frozen and pool.stats["merged"] == 0,
               "自动重复失效、移出后仍滚动或违反保序")
        _check(pool.move(log.ticket, start), "不能移回")
        log.until("move")
        returned = log.values[-1]
        _delay(.76)
        _check(pool.finish(log.ticket, start), "无法释放")
        log.until("up")
        _check(log.values[-1] > returned and w.value() == 250, "未恢复计时或误写原端")
        return dict(events=log.events, values=log.values, timesMs=log.times, stats=pool.stats)


def main():
    """启动独立离屏宿主，计时结果取当前一轮原始记录。"""
    _check(not QApplication.instance() and all(os.environ.get(k) == v for k, v in _ENV.items()), "需要软件离屏")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    _check(app.platformName() == "offscreen" and app.setStyle("Fusion"), "环境异常")
    result = dict(platform=app.platformName(), qt=qVersion(), scale=app.primaryScreen().devicePixelRatio(),
                  latency=_latency(), races=_races(), failures=_failures(), hold=_hold())
    _check(not app.allWindows() and not app.mouseButtons() and not app.findChildren(AsyncTool),
           "窗口、按键或进程调度器未释放")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
