"""用同一个交互调度器实际驱动 Qt 离屏进程和可选 Swing 无头进程。只验自有模型和控件。"""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from itertools import combinations
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, qVersion
from PySide6.QtGui import QKeyEvent, QMouseEvent, QPointingDevice, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QApplication, QTableView, QTreeView, QWidget
from shiboken6 import isValid

from .graphics_probe import _offscreen
from .header_port import HeaderPort
from .interaction import Interaction
from .qt_surface import QtSurface
from .range_port import RangePort
from .tool_geometry import Resize, SelectRange
from .widgets_probe import _check


_WIDTHS = (110, 103, 98, 129)
_PHASE = ("down", "move", "move", "move", "up")
_ORDERS = {"peer_first": "abababbbaa", "user_first": "abababaabb"}


class _Swing:
    """自有 JVM 只读取本实验的有限帧，数据经父子进程管道传递，不监听网络或桌面输入。"""

    def __init__(self):
        root = Path(__file__).resolve().parents[2]
        jdk = Path(os.environ["POINTER_LAB_JDK"])
        build = root / "build"
        self.process = subprocess.Popen(
            [str(jdk / "java.exe"), "-Djava.awt.headless=true", "-XX:-UsePerfData",
             f"-Djava.io.tmpdir={build / 'tmp'}", "-cp", str(build / "pointer-lab-swing"), "HeaderPort"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="ascii",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def call(self, command):
        """端口拒绝或回执缺失立即失败，不尝试重发同一动作。"""
        self.process.stdin.write(command+"\n")
        self.process.stdin.flush()
        reply = json.loads(self.process.stdout.readline())
        _check("error" not in reply, "Swing 端口拒绝")
        return reply

    def close(self):
        """关闭数据流并确认自有进程真正退出。"""
        try:
            self.process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate()
            raise
        _check(self.process.returncode == 0, "Swing 进程异常退出")


class _Log:
    """只在验收侧保存原生收件结果，尤其是在私有工具释放前的最后一帧。"""

    def __init__(self, port):
        self.port = port
        self.ack = self.sent = None

    def call(self, command):
        """不向被测对象传预期的目标或轨迹。"""
        result = self.port.call(command)
        if command.startswith("peer "):
            self.ack = result
            self.sent = command
        return result


@contextmanager
def _header(jvm, widths=_WIDTHS):
    """应用按正常方式创建标准表格。交互层只取得绑定后的公开端口。"""
    if jvm:
        jvm.call("reset " + " ".join(map(str, widths)))
        yield jvm
        return
    app = _offscreen()
    table = QTableView()
    table.setAttribute(Qt.WA_QuitOnClose, False)
    table.setModel(QStandardItemModel(4, len(widths), table))
    table.resize(1100, 230)
    for index, width in enumerate(widths):
        table.setColumnWidth(index, width)
    table.show()
    table.setFocus()
    app.processEvents()
    try:
        yield HeaderPort(table)
    finally:
        if isValid(table):
            table.close()
            table.deleteLater()
            app.sendPostedEvents(table, QEvent.DeferredDelete)
        _check(not isValid(table), "主端未释放")


@contextmanager
def _range(kind):
    """每个独立试验拥有一份新模型。"""
    port = RangePort(kind)
    try:
        yield port
    finally:
        port.close()


def _schedules():
    """保持各端内部顺序，排除完全串行的两种组合。"""
    for positions in combinations(range(10), 5):
        order = "".join("a" if i in positions else "b" for i in range(10))
        if order not in ("aaaaabbbbb", "bbbbbaaaaa"):
            yield order


def _event(log, hub, side, phase, point, mixed=False):
    """用户直接进入框架接收端。观察动作不接管用户输入。混投组两路都进原控件。"""
    if side == 0 or mixed:
        row = log.call("user " + phase + " " + " ".join(map(str, point)))
        if hub.ticket:
            _check(hub.observe(), "用户在独立目标上的操作导致中断")
    else:
        log.ack = None
        if phase == "down":
            hub.press(point)
        else:
            hub.advance(hub.ticket, point, release=phase == "up")
        row = log.ack
        _check(row is not None and hub.status == ("complete" if phase == "up" else "active"),
               f"原生工具缺少有效回执 {phase} {hub.status}")
    if not isinstance(log.port, _Swing):
        QApplication.processEvents()
    _check(row["clean"], "原端状态异常")
    return row


def _released(port, hub):
    """独立复查释放、事件总数和用户视图状态。"""
    row = port.call("read")
    _check(hub.status == "complete" and hub.ticket is None and not row["bound"] and row["clean"]
           and tuple(row["owner_events"]) == tuple(row["peer_events"]) == (1, 3, 1), "收件总数或资源清理异常")
    return row


def _resize(jvm, order, *, mixed=False, variant=0):
    """目标边界由每组初始原生几何导出。用独立的各列行程检查所有位置及未动列。"""
    widths = (_WIDTHS, (139, 121, 152, 99), (102, 155, 83, 144))[variant]
    subjects = ((0, 2), (1, 3), (0, 1))[variant]
    # 反向、跨过起点、末帧反向回拉。输入按主端当前视口生成，前列变化会带动后列整体位移。
    paths = ((0, 14, -7, 23, 23), (0, -11, 19, 8, 8))
    with _header(jvm, widths) as port:
        if variant == 1:
            port.call("swap 0 2")
        base = port.call("read")
        log = _Log(port)
        hub = Interaction(log, Resize())
        frames, n, values, failed = [], [0, 0], list(base["widths"]), False
        for label in order:
            side = int(label == "b")
            i = subjects[side]
            phase, delta = _PHASE[n[side]], paths[side][n[side]]
            n[side] += 1
            values[i] = base["widths"][i] + delta
            x = sum(values[:i+1])-1
            row = _event(log, hub, side, phase, (x,), mixed)
            failed |= row["widths"] != values or row["ids"] != base["ids"]
            if not mixed:
                for s, name in enumerate(("owner", "peer")):
                    expected = base["ids"][subjects[s]] if 0 < n[s] < 5 else -1
                    _check(row[name] == expected, "原生抓取列改变")
                _check(not failed, "列宽未达到各自预定位置或其它列被影响")
            frames.append(dict(action=("peer" if side else "user")+" "+phase, x=x,
                               local_x=int(log.sent.split()[-1]) if side and not mixed else x,
                               **{key: row[key] for key in ("widths", "owner", "peer", "ids")}))
        if mixed:
            _check(failed, "单表头混投没有复现串扰")
        else:
            final = _released(port, hub)
            _check(final["widths"] == values and final["revision"] == base["revision"] + 6, "释放改变了列宽")
        return frames


def _rect(a, b):
    """独立构造验收用的期望区域。"""
    return sorted((i, j) for i in range(9) for j in range(5)
                  if (a[0]-i)*(b[0]-i) <= 0 and (a[1]-j)*(b[1]-j) <= 0)


def _points(port):
    """只用实际可见中心生成鼠标输入。"""
    return {(r, c): (x, y) for r, c, x, y in port.call("read")["cells"]}


def _select(kind, order, *, mixed=False):
    """两路各从一端向内拖动，逐帧核对两组真实选区及活动端。"""
    paths = (((0, 0), (1, 1), (2, 1), (3, 2), (3, 2)),
             ((8, 4), (7, 3), (6, 3), (5, 2), (5, 2)))
    with _range(kind) as port:
        log, pts = _Log(port), _points(port)
        hub = Interaction(log, SelectRange())
        frames, n, failed = [], [0, 0], False
        for label in order:
            side = int(label == "b")
            phase, dest = _PHASE[n[side]], paths[side][n[side]]
            n[side] += 1
            row = _event(log, hub, side, phase, pts[dest], mixed)
            expected = _rect(paths[0][0], paths[0][n[0]-1]) if n[0] else []
            failed |= row["owner"] != expected
            if not mixed:
                _check(not failed and not row["revision"], "主端选择或模型串扰")
                if row["bound"]:
                    _check(row["peer"] == _rect(paths[1][0], paths[1][n[1]-1])
                           and row["peer_current"] == paths[1][n[1]-1], "私有选区未推进")
                if n[0]:
                    _check(row["owner_current"] == paths[0][n[0]-1], "用户活动端改变")
            frames.append(dict(action=("peer" if side else "user")+" "+phase,
                               owner=row["owner"], peer=row["peer"]))
        if mixed:
            _check(failed, "单视图混投没有复现串扰")
        else:
            _check(_released(port, hub)["owner"] == expected, "撤销私有选择改变用户原选择")
        return frames


def _examples(run):
    """交错回放不从验收计数抽样伪造。"""
    return {key: run(order) for key, order in _ORDERS.items()} | {"mixed": run(_ORDERS["peer_first"], mixed=True)}

def _other_layout(jvm):
    """在不同列数、重排和不等宽下，按真实序号拖动，初始位置不用开发样例。"""
    width = [82, 91, 104, 67, 102, 77, 124]
    with _header(jvm, width) as port:
        initial = port.call("swap 5 2")
        before = initial["widths"]
        user, peer = 1, 5
        a, b = initial["edges"][user]-1, initial["edges"][peer]-1
        log = _Log(port)
        flow = Interaction(log, Resize())
        for side, phase, x in ((1, "down", b), (0, "down", a), (1, "move", b+15),
                               (0, "move", a-21), (1, "move", b-13), (0, "up", a-21), (1, "up", b-13)):
            _event(log, flow, side, phase, (x,))
        final = port.call("read")
        expect = list(before)
        expect[user] -= 21
        expect[peer] += 8
        _check(flow.status == "complete" and final["widths"] == expect and final["ids"] == initial["ids"]
               and not final["bound"] and final["clean"], "新布局的逻辑列或结果错误")
        return final["widths"]


def _long(jvm):
    """两路均按住，交替改变方向九十六轮，主端每帧都继续由原生工具响应。"""
    with _header(jvm) as port:
        log = _Log(port)
        hub = Interaction(log, Resize())
        a, b = _WIDTHS[0]-1, sum(_WIDTHS[:3])-1
        _event(log, hub, 0, "down", (a,))
        _event(log, hub, 1, "down", (b,))
        trail = []
        for i in range(96):
            dx, dy = (17*i+3) % 41-20, (13*i+7) % 37-18
            user = _event(log, hub, 0, "move", (a+dx,))
            peer = _event(log, hub, 1, "move", (b+dx+dy,))
            _check(user["widths"][0] == _WIDTHS[0]+dx
                   and peer["widths"] == [_WIDTHS[0]+dx, _WIDTHS[1], _WIDTHS[2]+dy, _WIDTHS[3]]
                   and peer["owner"] == 0 and peer["peer"] == 2, "持续拖动中出现累积误差")
            current = port.call("read")
            _check(current == peer, "原生回执与下一轮事件处理后的状态不符")
            trail.append(peer["widths"])
        _event(log, hub, 1, "up", (b+dx+dy,))
        final = _event(log, hub, 0, "up", (a+dx,))
        _check(not final["bound"] and tuple(final["peer_events"]) == tuple(final["owner_events"]) == (1, 96, 1),
               "长期操作的事件数量异常")
        return trail


def _burst(jvm, transient):
    """只在用户按下和一串移动结束后观察，验证中间往返被记录且不会掩盖目标接管。"""
    with _header(jvm) as port:
        flow = Interaction(port, Resize())
        a, b = _WIDTHS[0]-1, sum(_WIDTHS[:3])-1
        port.call(f"user down {a}")
        ticket = flow.press((b,))
        _check(ticket, "密集输入未建立第二路")
        for i in range(64):
            x = a + (i*11 + 17) % 43 - 21
            port.call(f"user move {x}")
            if transient and i == 32:
                port.call("set 2 77")
                port.call(f"set 2 {_WIDTHS[2]}")
        before = port.call("read")
        _check(before["resizes"][0] == 64 and before["owner_events"][1] == 64, "密集输入证据不完整")
        end = b + (x-a) + 13
        next_ticket = flow.advance(ticket, (end,))
        if transient:
            _check(not next_ticket and flow.status == "conflict", "目标改动后还原被当成用户普通移动")
        else:
            _check(next_ticket, "可归属的连续原生移动未能恢复")
            flow.advance(next_ticket, (end,), release=True)
            _check(flow.status == "complete", "移动结束后不能正常释放")
        final = port.call(f"user up {x}")
        _check(final["widths"] == [x+1, _WIDTHS[1], _WIDTHS[2]+(0 if transient else 13), _WIDTHS[3]]
               and not final["bound"] and final["clean"], "密集输入的原端或目标结果错误")
        return [flow.status, *final["owner_events"], *final["peer_events"]]


def _conflict(jvm, case):
    """人为制造列重排、短暂接管、跨代次事件和回执丢失。允许已生效的改动保留，不能越界重试。"""
    with _header(jvm) as port:
        log = _Log(port)
        hub = Interaction(log, Resize())
        x = sum(_WIDTHS[:3])-1
        if case in ("occupied", "dependent", "interior"):
            px = {"occupied": x, "dependent": sum(_WIDTHS)-1, "interior": sum(_WIDTHS[:2])+14}[case]
            port.call(f"user down {px}")
            _check(not hub.press((x,)) and hub.status == "conflict", "未阻止共享目标、列内点击或几何连带位移")
            final = port.call(f"user up {px}")
            _check(final["widths"] == list(_WIDTHS) and not final["bound"], "冲突预检已改写布局")
            return hub.status
        t = hub.press((x,))
        _check(t, "未进入原生按住状态")
        if case == "recreate":
            port.call("detach")
            new = port.call("attach")
            hub.advance(t, (x+7,))
            _check(hub.status == "unknown" and new == port.call("read"), "旧请求卸载了其它私有工具")
            port.call("detach")
            return hub.status
        if case == "reset":
            current = port.call("reset " + " ".join(map(str, _WIDTHS)))
            hub.cancel(t)
            _check(hub.status == "unknown" and current == port.call("read"), "旧代次影响了同样布局的新主表")
            return hub.status
        if case == "destroy":
            peer = port.peer
            port.table.deleteLater()
            QApplication.sendPostedEvents(port.table, QEvent.DeferredDelete)
            hub.cancel(t)
            _check(not isValid(peer) and hub.status == "unknown", "宿主销毁后私有工具残留")
            return hub.status
        if case == "late":
            send = log.call

            def late(command):
                """动作已经完成，解绑回执返回前主端修改了作品，不能沿用先前的成功判断。"""
                row = send(command)
                if command == "detach":
                    port.call("set 2 113")
                return row

            log.call = late
            hub.advance(t, (x,), release=True)
            final = port.call("read")
            _check(hub.status == "unknown" and final["widths"][2] == 113 and not final["bound"],
                   "释放回执掩盖后续写入")
            return hub.status
        if case in ("ack", "nested", "interrupt"):
            send = log.call

            def intercept(command):
                """仅在观察到真实事件已经送达后插入停止或模拟丢失回执。"""
                state = send(command)
                if command.startswith("peer move"):
                    if case == "ack":
                        raise RuntimeError("模拟回执丢失")
                    if case == "nested":
                        hub.advance(t, (x+44,))
                        hub.cancel(t)
                    else:
                        port.call(f"user down {x+7}")
                        port.call(f"user up {x+7}")
                return state

            log.call = intercept
            hub.advance(t, (x+7,))
            state = port.call("read")
            _check(hub.status == ("cancelled" if case == "nested" else "unknown")
                   and state["widths"][2] == _WIDTHS[2]+7 and not state["bound"]
                   and not hub.advance(t, (x+14,)) and port.call("read") == state
                   and tuple(state["peer_events"]) == (1, 1, 0), "重入、接管或回执丢失后重复投递")
            return hub.status
        if case == "thread":
            thread = Thread(target=lambda: (hub.advance(t, (x+7,)), hub.cancel(t)))
            thread.start()
            thread.join()
            _check(hub.ticket is t and hub.cancel(t), "跨线程干扰当前代次")
        elif case == "transient":
            port.call(f"user down {x}")
            port.call(f"user up {x}")
        elif case == "reorder":
            port.call("swap 1 2")
            port.call("swap 2 1")
        elif case == "restore":
            port.call("set 2 77")
            port.call(f"set 2 {_WIDTHS[2]}")
        elif case == "displace":
            port.call(f"user down {sum(_WIDTHS)-1}")
        elif case == "takeover":
            port.call(f"user down {x}")
        elif case not in ("missed", "limit"):
            raise ValueError(case)
        before = port.call("read")
        hub.advance(t, (0 if case == "limit" else x+7,), release=case == "missed")
        after = port.call("read")
        _check(hub.status == ("cancelled" if case == "thread" else "conflict") and not after["bound"]
               and after["widths"] == before["widths"] and after["owner"] == before["owner"]
               and tuple(after["peer_events"]) == (1, 0, 0), "未停止过期手势")
        if case in ("displace", "takeover"):
            i = after["owner"]
            y = after["edges"][i]+7
            port.call(f"user move {y}")
            final = port.call(f"user up {y}")
            _check(final["widths"][i] == _WIDTHS[i]+8, "用户接管后无法继续原操作")
        return hub.status


def _renew(jvm):
    """连续取消时不合成尾帧。此前已完成的改变保留，主端继续最初的抓取。"""
    with _header(jvm) as port:
        hub = Interaction(port, Resize())
        port.call(f"user down {_WIDTHS[0]-1}")
        old = None
        for i in range(40):
            x = port.call("read")["edges"][2]-1
            ticket = hub.press((x,))
            _check(ticket and not hub.cancel(old) and not hub.advance(old, (x+12,)), "旧票作用于新一轮")
            old = hub.advance(ticket, (x+1 if i%2 == 0 else x-1,))
            _check(old and hub.cancel(old) and hub.status == "cancelled", "未释放私有工具")
            state = port.call("read")
            _check(not state["bound"] and state["clean"] and state["owner"] == 0
                   and state["widths"][2] == _WIDTHS[2] + int(i%2 == 0), "取消改变了已生效值或原端抓取")
        port.call("user move 128")
        final = port.call("user up 128")
        _check(tuple(final["peer_events"]) == (40, 40, 0) and tuple(final["owner_events"]) == (1, 1, 1)
               and final["widths"] == [129, *_WIDTHS[1:]], "取消捏造松手或中断了主端操作")
        return final["peer_events"]


def _selection_conflict(kind, case):
    """同一片选区、等待期间模型变化和突发短暂接管都必须作废。"""
    with _range(kind) as port:
        pts = _points(port)
        hub = Interaction(port, SelectRange())
        anchor = (1, 0) if case == "keys" else (7, 3)
        t = hub.press(pts[anchor])
        _check(t, "未建立独立选择")
        if case == "keys":
            for key in (Qt.Key_Down, Qt.Key_Up):
                QApplication.sendEvent(port.owner, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
            x, y = pts[(4, 2)]
            port.call(f"user down {x} {y}")
        elif case == "rebuild":
            port.call("change")
            port.call("change")
        elif case == "takeover":
            x, y = pts[anchor]
            port.call(f"user down {x} {y}")
        elif case not in ("intersect", "missing", "outside"):
            raise ValueError(case)
        before = port.call("read")
        end = {"intersect": pts[(0, 0)], "outside": (5000, 5000)}.get(case, pts[(5, 3)])
        hub.advance(t, end, release=case == "missing")
        after = port.call("read")
        _check(hub.status == "conflict" and not after["bound"] and after["owner"] == before["owner"]
               and after["owner_current"] == before["owner_current"] and tuple(after["peer_events"]) == (1, 0, 0),
               "目标已变化但仍继续选择")
        return hub.status


def _window_event(root, phase, point):
    """只给离屏根窗口主端坐标，由 Qt 正常命中、捕获和释放。"""
    kind = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}[phase]
    event = QMouseEvent(kind, QPointF(point), QPointF(point), QPointF(root.mapToGlobal(point)),
                        Qt.NoButton if phase == "move" else Qt.LeftButton,
                        Qt.NoButton if phase == "up" else Qt.LeftButton,
                        Qt.NoModifier, QPointingDevice.primaryPointingDevice())
    QApplication.sendEvent(root.windowHandle(), event)


def _root(kind, reverse):
    """给接入层的只有根窗口和坐标。独立控件、不同布局、遮挡及重新借用均走同一入口。"""
    root = QWidget()
    root.setAttribute(Qt.WA_QuitOnClose, False)
    root.resize(960, 480)
    view = (QTreeView if kind == "tree" else QTableView)(root)
    view.setGeometry(121 if reverse else 39, 77 if reverse else 24, 790, 370)
    view.setModel(QStandardItemModel(7, 5, view))
    view.setSelectionBehavior(QAbstractItemView.SelectItems)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection)
    for i in range(5):
        view.setColumnWidth(i, 77+9*i if reverse else 119-5*i)
    root.show()
    view.setFocus()
    QApplication.processEvents()
    original = view.model(), view.selectionModel(), view.viewport()
    widgets = set(QApplication.allWidgets())

    def locate(i, j):
        """只由夹具产生点击点。窗口内相同视图的表头与主体绑定不同工具。"""
        if kind == "header":
            header = view.horizontalHeader()
            edge = header.sectionViewportPosition(i) + header.sectionSize(i)
            return header.viewport().mapTo(root, QPoint(edge-1+j, header.height()//2))
        return view.viewport().mapTo(root, view.visualRect(view.model().index(i, j)).center())

    try:
        down = locate(3, 0) if kind == "header" else locate(6, 4)
        try:
            QtSurface(root, QPoint(2, 2))
        except ValueError:
            pass
        else:
            raise RuntimeError("空白区域被绑定")
        for _ in range(3):
            surface = QtSurface(root, down)
            try:
                QtSurface(root, down)
            except ValueError:
                pass
            else:
                raise RuntimeError("同一控件被重复绑定")
            ticket = surface.press(down)
            _check(ticket and surface.flow.cancel(ticket), "重新接入失败")
            surface.close()
            _check(set(QApplication.allWidgets()) == widgets, "解绑残留视图")
        # 覆盖原坐标后，即使原生对象仍在，也不可按旧命中继续拖动。
        surface = QtSurface(root, down)
        ticket = surface.press(down)
        cover = QWidget(root)
        cover.setGeometry(down.x()-2, down.y()-2, 6, 6)
        cover.show()
        _check(ticket and not surface.advance(ticket, down) and surface.flow.status == "conflict",
               "被遮挡时继续投递")
        surface.close()
        cover.hide()
        cover.deleteLater()
        QApplication.sendPostedEvents(cover, QEvent.DeferredDelete)
        surface = QtSurface(root, down)
        widths = [view.columnWidth(i) for i in range(5)]
        _window_event(root, "down", locate(0, 0))
        ticket = surface.press(down)
        _window_event(root, "move", locate(0, 10) if kind == "header" else locate(1, 1))
        pos = locate(3, 17) if kind == "header" else locate(5, 3)
        ticket = surface.advance(ticket, pos)
        active = surface.port.call("read")
        _check(ticket and active["clean"] and active["owner_events"] == (1, 1, 0)
               and active["peer_events"] == (1, 1, 0), "根窗口没有保持两路按住")
        if kind != "header":
            _check(active["peer"] == _rect((6, 4), (5, 3)), "另一视图原生选择不符")
        surface.advance(ticket, pos, release=True)
        _check(surface.flow.status == "complete", "根窗口下的原生工具未正常释放")
        surface.close()
        _check(QApplication.mouseButtons() == Qt.LeftButton and view.hasFocus(), "用户抓取或焦点丢失")
        end = locate(0, 5) if kind == "header" else locate(2, 2)
        _window_event(root, "move", end)
        _window_event(root, "up", end)
        _check(original == (view.model(), view.selectionModel(), view.viewport())
               and QApplication.mouseButtons() == Qt.NoButton and set(QApplication.allWidgets()) == widgets,
               "移除私有工具后改变主端绑定或残留控件")
        if kind == "header":
            widths[0] += 15
            widths[3] += 17
            _check(widths == [view.columnWidth(i) for i in range(5)], "主端原生拖动未延续")
        else:
            _check(sorted((i.row(), i.column()) for i in view.selectedIndexes()) == _rect((0, 0), (2, 2)),
                   "移除后原生选择未延续")
        # 列宽工具和内容选择工具共享一张表。跨区域按下可能不改变原活动项，仍须撤销。
        if kind == "header":
            down = locate(3, 0)
            surface = QtSurface(root, down)
            ticket = surface.press(down)
            cell = view.viewport().mapTo(root, view.visualRect(view.model().index(0, 0)).center())
            _window_event(root, "down", cell)
            _window_event(root, "up", cell)
            _check(ticket and not surface.advance(ticket, locate(3, 8)) and not surface.flow.ticket
                   and [view.columnWidth(i) for i in range(5)] == widths, "原控件的另一个视口接管被忽略")
            surface.close()
        return dict(bindings=6 if kind == "header" else 5, overlap=True, after_close=True)
    finally:
        root.close()
        root.deleteLater()
        QApplication.sendPostedEvents(root, QEvent.DeferredDelete)


def _cases(run):
    """每种交叠时序单独核对，共用调度器不接收验收答案。"""
    counts = [0, 0]
    for i, order in enumerate(_schedules()):
        run(order, i)
        counts[int(order[-1] == "b")] += 1
    return counts


def probe(jvm=None):
    """两种运行时使用同一份表头计划、几何约束和原生结果判据。"""
    guards = ("occupied dependent interior recreate ack late nested interrupt thread transient reorder restore displace "
              "takeover missed limit").split()
    guards.append("reset" if jvm else "destroy")
    output = dict(header=dict(
        examples=_examples(lambda order, **kw: _resize(jvm, order, **kw)),
        orders=_cases(lambda order, i: _resize(jvm, order, variant=i%3)),
        layout=_other_layout(jvm), trail=_long(jvm), renew=_renew(jvm),
        burst=[_burst(jvm, f) for f in (False, True)], guards={key: _conflict(jvm, key) for key in guards}))
    if jvm:
        return dict(output, platform="headless")
    for kind in ("table", "tree"):
        output[kind] = dict(examples=_examples(lambda order, **kw: _select(kind, order, **kw)),
                            orders=_cases(lambda order, i: _select(kind, order)),
                            guards={case: _selection_conflict(kind, case) for case in
                                    ("keys", "rebuild", "takeover", "intersect", "missing", "outside")})
    output["root"] = {k: [_root(k, reverse) for reverse in (False, True)] for k in ("header", "table", "tree")}
    _check(not QApplication.allWidgets(), "关闭后仍有 Qt 控件")
    return dict(output, platform="offscreen", qt=qVersion())


if __name__ == "__main__":
    if sys.argv[1:] == ["--swing"]:
        swing = _Swing()
        try:
            result = probe(swing)
        finally:
            swing.close()
    elif len(sys.argv) == 1:
        app = _offscreen()
        result = probe()
    else:
        raise SystemExit("仅支持默认 Qt 离屏实验或 --swing 无头实验")
    print(json.dumps(result))
