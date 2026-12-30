"""Observe Win32 input routing. Never attach input queues or restore focus."""

import ctypes as c
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from ctypes import wintypes as w
from dataclasses import dataclass
from time import perf_counter, sleep

import win32api
import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows.input_events import Visits, belongs, listener
from nowtime.core.observation import Activity, Group, Screen, Takeover


class _Gui(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("flags", w.DWORD),
        ("active", w.HWND),
        ("focus", w.HWND),
        ("capture", w.HWND),
        ("menu", w.HWND),
        ("move", w.HWND),
        ("caret", w.HWND),
        ("area", w.RECT),
    ]


_info = d._user.GetGUIThreadInfo
_info.argtypes = (w.DWORD, c.POINTER(_Gui))
_info.restype = w.BOOL


def track(source, enabled, stop):
    """仅在固定窗口的自主会话中订阅输入事件。不跟随、扩展或枚举其它目标。"""
    if not enabled or source.monitor or source.follow or any(peer.follow for peer in source.peers):
        return nullcontext()
    return Visits(source, stop, current)


@dataclass(frozen=True)
class Routing:
    foreground: int
    keyboard: int
    capture: int
    known: bool = True
    menu: int = 0
    move: int = 0
    caret: int = 0

    def owners(self):
        """观察、提交和回读使用相同的输入归属，不跟踪按键内容。"""
        return ((self.foreground, "前台"), (self.keyboard, "键盘焦点"), (self.capture, "鼠标捕获"),
                (self.menu, "菜单"), (self.move, "窗口移动"), (self.caret, "插入符"))


def current():
    """Retrieve only window identifiers. An unstable foreground has no trustworthy focus."""
    info = _Gui()
    info.size = c.sizeof(info)
    active = gui.GetForegroundWindow()
    if (
        active
        and _info(0, c.byref(info))
        and info.active == active
        and gui.GetForegroundWindow() == active
    ):
        return Routing(active, info.focus or 0, info.capture or 0,
                       menu=info.menu or 0, move=info.move or 0, caret=info.caret or 0)
    return Routing(gui.GetForegroundWindow(), 0, 0, False)


_BUTTONS = (wc.VK_LBUTTON, wc.VK_RBUTTON, wc.VK_MBUTTON, wc.VK_XBUTTON1, wc.VK_XBUTTON2,
            wc.VK_SHIFT, wc.VK_CONTROL, wc.VK_MENU, wc.VK_LWIN, wc.VK_RWIN)


def _sample_click(hwnd, *, submitting=False, released=False, attribute=True):
    """接收线程和真实路由始终检查。仅在有条件归因时比较真人输入时间和位置。"""
    try:
        stamp = win32api.GetLastInputInfo() if attribute else None
        thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not thread or not pid:
            raise Takeover("无法核对点击接收者，已暂停操作。")
        info = _Gui()
        info.size = c.sizeof(info)
        root = d.foreground_root(hwnd)
        route = require_background(root)
        point = gui.GetCursorPos() if attribute else None
        if not _info(thread, c.byref(info)):
            raise Takeover("无法核实点击接收线程的输入归属，已暂停操作。")
        if info.capture or info.menu or info.move:
            if submitting:
                raise Takeover("目标线程正在处理鼠标捕获、菜单或窗口移动，未发送点击。")
            if released:
                raise Takeover("点击后目标线程仍持有鼠标捕获、菜单或窗口移动，已暂停操作。")
        busy = (not attribute or route.capture or route.menu or route.move or info.menu or info.move
                or any(win32api.GetAsyncKeyState(key) & 0x8000 for key in _BUTTONS)
                or stamp != win32api.GetLastInputInfo())
        # 用户可以操作其它窗口，此时放弃归因。切到目标或路由未知则必须让出。
        if require_background(root) != route or busy:
            return None
        return (thread, pid, route, stamp, point), info.capture or 0
    except Takeover:
        raise
    except (gui.error, OSError, d.DesktopError) as exc:
        raise Takeover("点击期间无法核对输入归属，已暂停操作。") from exc


class _Click:
    """同步点击的输入归因。无法举证时只保留原有输入事件，不能改变本次许可。"""

    def __init__(self, hwnd, require_pair):
        """不将取景、命中复核或等待时间计入实际输入。"""
        self.hwnd = hwnd
        self.require_pair = require_pair
        self.tracker = None
        self.capture = self.baseline = None
        self.down = self.releasing = self.up = self.deadline = None
        self.submitted = self.held = self.released = False

    def wrap(self, permit):
        """保留原许可的检查、等待和取消逻辑。"""
        self.is_set, self.wait = permit.is_set, permit.wait
        self._permit = permit
        return self

    def sample(self, *, submitting=False, released=False):
        """直接路由冲突独立于捕获通知。抬起后路由恢复也不能撤销已经发生的接管。"""
        try:
            return _sample_click(self.hwnd, submitting=submitting, released=released,
                                 attribute=self.tracker is not None and (submitting or self.capture is not None))
        except Takeover:
            if self.tracker is not None:
                self.tracker.conflict()
            raise

    def _prepare(self):
        """采样必须在最后一次 UIA 检查之后、许可占用之前，此时仍按普通事件处理。"""
        self.tracker = listener(self.hwnd)
        sample = self.sample(submitting=True)
        if sample:
            self.baseline = sample[0]
        if self.require_pair and (not self.baseline or not self.tracker
                                  or not 0 < ((win32api.GetTickCount()-self.baseline[3]) & 0xffffffff) < 0x80000000):
            raise Takeover("不能独立核对目标的按下与释放，未发送点击。")

    def before_write(self):
        """原许可提交后才允许关联这对同步消息，准备期间的捕获不能算作本次点击。"""
        self._permit.before_write(check=self._prepare)
        self.submitted = True
        if self.baseline:
            thread, pid, _, stamp, _ = self.baseline
            if 0 < ((win32api.GetTickCount()-stamp) & 0xffffffff) < 0x80000000:
                self.capture = self.tracker.begin_capture(self.hwnd, thread, pid)

    def _release(self):
        """允许应用在抬起回执后由消息循环释放。只读等待，不帮它释放或补发输入。"""
        self.deadline = perf_counter() + .05
        sample = self.sample()
        while self.held and sample == (self.baseline, self.hwnd) and not self.capture.invalid:
            left = self.deadline-perf_counter()
            if left <= 0:
                return
            sleep(min(.003, left))
            sample = self.sample()
        self.up = win32api.GetTickCount()
        self.released = self.held and sample == (self.baseline, 0) and perf_counter() <= self.deadline

    def progress(self, publish):
        """每次发送成功返回后核对真实状态。无论能否认领，都照常发布虚拟指针进度。"""
        def report(fraction, pressed):
            """按下须实际持有目标捕获，抬起须实际释放，缺任一回执都不能认领。"""
            if self.capture is None:
                self.sample(released=not pressed)
            else:
                if pressed and self.down is None and self.up is None:
                    self.down = win32api.GetTickCount()
                    self.held = self.sample() == (self.baseline, self.hwnd)
                elif not pressed and self.down is not None and self.up is None:
                    self._release()
                else:
                    self.capture.invalid = True
            publish(fraction, pressed)
            if self.capture is not None and pressed:
                if self.held and self.sample() != (self.baseline, self.hwnd):
                    self.capture.invalid = True
                self.releasing = win32api.GetTickCount()
        return report


@contextmanager
def directed_click(hwnd, *, require_pair=False):
    """仅在按下和释放都经核实后认领短暂捕获。队列输入还要求匹配的系统事件。"""
    click = _Click(hwnd, require_pair)
    valid = False
    accepted = False
    try:
        yield click
        if click.submitted:
            # WinEvent 只用于配对归因。等待结束后仍要直接确认接收线程已经释放，
            # 包括其它窗口正在使用、没有唯一监听者或没有捕获通知的点击。
            paired = (click.capture is not None and click.released
                      and click.capture.ready.wait(max(0, click.deadline-perf_counter()))
                      and perf_counter() <= click.deadline)
            final = click.sample(released=True)
            valid = paired and final == (click.baseline, 0)
    finally:
        if click.capture is not None:
            accepted = click.capture.resolve(click.down, click.releasing, click.up, valid, click.held)
    if require_pair and not accepted:
        raise Takeover("未核实按下和释放的完整通知，请检查结果，不会重复点击。")


def activity(snapshot, previous=None, *, control=False):
    """只投影到获准的窗口和当帧控件，不收集其它窗口标题或用户输入内容。"""
    if isinstance(snapshot, Group):
        windows = snapshot.clients
    elif isinstance(snapshot, Screen):
        windows = tuple(r.client for r in snapshot.regions)
    else:
        windows = (snapshot,)
    try:
        state = current()
        if not state.known or not state.foreground:
            return Activity(False, entered=previous.entered if previous else ())
        touched, controls = [], []
        earlier = dict(previous.entered) if previous else {}
        occupied = {h for h, _ in previous.occupied} if previous else set()
        last = {}
        for window in windows:
            if window is None:
                continue
            hwnd = window.hwnd
            if hwnd in earlier:
                last[hwnd] = earlier[hwnd]
            root = d.foreground_root(hwnd)
            signals = [
                label for handle, label in state.owners()
                if belongs(root, handle) and (not control or label in ("鼠标捕获", "菜单", "窗口移动"))
            ]
            if signals:
                touched.append((hwnd, "、".join(signals)))
                if hwnd not in occupied:
                    last[hwnd] = snapshot.created
        affected = {h for h, _ in touched}
        if affected:
            for i in range(len(snapshot.controls)):
                slot = snapshot.owners[i][0] if isinstance(snapshot, (Group, Screen)) else 0
                if windows[slot] and windows[slot].hwnd in affected:
                    controls.append(i + 1)
        return Activity(True, tuple(touched), tuple(controls), tuple(last.items()))
    except (gui.error, OSError, d.DesktopError):
        return Activity(False, entered=previous.entered if previous else ())


_controlled = ContextVar("nowtime_controlled_window", default=None)


@contextmanager
def control_scope(window):
    """只在本次受控动作的执行线程中，把授权的可见窗口当作前台目标。"""
    root = d.foreground_root(window.hwnd)
    d._guard(window)
    state = current()
    if not state.known or state.foreground != root or state.capture or state.menu or state.move:
        raise Takeover("前台或键鼠状态已变化，已暂停操作。")
    token = _controlled.set(root)
    try:
        yield
    finally:
        _controlled.reset(token)


def observe_route(root, grant):
    """逐步规划可以读取获准的前台窗口。实际操作仍由 control_scope 逐步检查。"""
    if (getattr(getattr(grant, "options", None), "foreground_control", False) is True
            and _controlled.get() is None and not grant.is_set()
            and any(d.foreground_root(hwnd) == root for hwnd, _ in grant.targets)):
        state = current()
        if state.known and state.foreground == root and not (state.move or state.menu or state.capture):
            return state
    return require_background(root)


def require_background(root):
    """返回已核对的路由快照，后续比较不再以抢焦点后的样本为基准。"""
    state = current()
    active = _controlled.get()
    if active is not None:
        if not state.known or state.foreground != active or state.move:
            raise Takeover("前台窗口已变化，已让出控制。")
        if root == active:
            return state
        # 文件跨窗核对的另一端仍需满足原有未占用条件。
    if not state.known:
        raise Takeover("输入焦点尚未稳定，已暂停本步。")
    if not state.foreground or any(
        belongs(root, handle)
        for handle, _ in state.owners()
    ):
        raise Takeover("请先切到其他窗口，再继续后台操作。")
    return state


def verify(before, after, root):
    """仅检查目标引起的路由变化，不抢回其它窗口的输入。"""
    if not before.known or not after.known:
        raise Takeover("暂时无法核实输入焦点，请检查本步结果。")
    if _controlled.get() == root:
        if before.foreground != root or after.foreground != root or after.move or after.capture != before.capture:
            raise Takeover("操作期间前台或鼠标捕获已改变，请核对结果。")
        return
    if before.foreground != after.foreground and belongs(root, after.foreground):
        raise Takeover("目标应用自行切到前台，已暂停，请检查结果。")
    if before.keyboard != after.keyboard and belongs(root, after.keyboard):
        raise Takeover("目标应用切换了键盘焦点，已暂停，请检查结果。")
    if before.capture != after.capture and belongs(root, after.capture):
        raise Takeover("目标应用捕获了鼠标，已暂停，请检查结果。")
    for (old, _), (new, label) in zip(before.owners()[3:], after.owners()[3:]):
        if old != new and belongs(root, new):
            raise Takeover(f"目标应用改变了{label}归属，已暂停，请检查结果。")
