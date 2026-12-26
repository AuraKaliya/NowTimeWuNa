"""只在已配对的子会话或独立来宾内使用其前台指针。不激活窗口，不向主机桌面投递。"""

import sys
from contextlib import contextmanager, nullcontext
from threading import Event, RLock, get_ident
from time import monotonic

import win32api
import win32con as wc
import win32gui as gui
import win32process
import win32ts

from nowtime.adapters.windows import foreground as d, input_focus, startup, window_tree, workspace_pipe
from nowtime.application.actions import pointer
from nowtime.core.observation import DesktopError, FrameMoved, Takeover
from nowtime.paths import PATHS


class FocusWatch(startup.StartupWatch):
    """只订阅已在前台的工作进程。再次取得前台意味着中途失去过输入权。"""

    def __init__(self, source):
        """不跟踪其它应用的进程、窗口、键盘或鼠标内容。"""
        super().__init__(source.pid)
        self.hwnd, self.thread = source.hwnd, get_ident()

    def verify(self):
        """阻塞等待模型期间也可能短暂切走再切回。每个写入边界先收取已排队的通知。"""
        try:
            if (get_ident() != self.thread or gui.PumpWaitingMessages()
                    or gui.GetForegroundWindow() != self.hwnd):
                self.activated = True
        except (gui.error, OSError) as exc:
            self.activated = True
            raise Takeover("无法核实工作桌面的前台归属。") from exc
        if self.activated:
            raise Takeover("工作桌面前台曾切换，已让出输入。")


class _GuestInput:
    """来宾配对期间仅保存会话最近输入时间。真人在同一窗口活动也应让出。"""

    def __init__(self):
        """由已核实来宾配对的工作端建立，跨指令沿用，不跨重新配对。"""
        self._lock = RLock()
        self.changed = False
        self.stamp = self.sample()

    def sample(self):
        """若不能读到本登录会话的时间，不推断为空闲。"""
        try:
            return win32api.GetLastInputInfo() & 0xffffffff
        except (gui.error, OSError) as exc:
            self.changed = True
            raise Takeover("无法核对工作桌面最近的输入。") from exc

    def verify(self):
        """时间戳只比较相等性。即使回绕、倒退或后来恢复，也不恢复已失效的授权。"""
        with self._lock:
            if self.changed or self.stamp != self.sample():
                self.changed = True
                raise Takeover("工作桌面检测到其它输入，已让出操作。")

    @contextmanager
    def writing(self, release):
        """取景线程不能把输入调用与时间回读之间的短暂差异当成接管。释放不受撤销阻挡。"""
        with self._lock:
            if not release:
                self.verify()
            # 使用本次提交的系统时刻。不得将系统调用期间出现的任意新时间都认作自己。
            issued = win32api.GetTickCount() & 0xffffffff
            yield issued
            observed = self.sample()
            if observed not in (self.stamp, issued):
                self.changed = True
                raise Takeover("工作桌面提交期间检测到其它输入，已停止。")
            self.stamp = observed


class Binding:
    """在工作端由用户选择一个普通顶层窗口，绑定到本次进程及手势授权。"""

    def __init__(self, options, permit, owner, *, guest=None):
        """绑定只可用于本指令，控制台或已断开的会话不能订阅焦点。"""
        self.child = PATHS.work_session
        self._vm = getattr(PATHS, "guest", False)
        self.guest = guest
        self.options, self.source = options, options.source
        self.permit, self.owner = permit, owner
        self.foreground = options.visual_explore
        self.gestures = tuple(options.visual_gestures)
        self._thread = self._watch = None
        self.taken = Event()
        self._used = self._closed = False
        if (guest is not None and (not self._vm or type(guest) is not _GuestInput)
                or not self.source or not self.source.hwnd or self.source.follow or self.source.peers
                or self.source.monitor or not options.autonomous or not options.progressive
                or self.source.vision != self.foreground or options.mic or options.native or options.deep):
            raise DesktopError("工作桌面仅允许已单独授权的固定窗口。")
        self.check()
        if self._vm and self.guest is None:
            self.guest = _GuestInput()

    @contextmanager
    def monitor(self):
        """覆盖首次取景、模型等待、提交和核验。后台协作无需取得或监听前台。"""
        if self._used:
            raise DesktopError("工作桌面绑定已使用。")
        self._used = True
        try:
            self.check()
            with FocusWatch(self.source) if self.foreground else nullcontext() as watch:
                self._watch = watch
                self.check()
                yield
        finally:
            self._closed, self._watch = True, None

    def check(self, snap=None, *, receiver=None):
        """检查进程出生信息、会话、窗口及路由。前台能力不能借错误配置在主进程中使用。"""
        return self._check(snap, receiver, observing=False)

    def check_observation(self):
        """取景线程只读现场，不能代替执行线程收取 WinEvent 或认领鼠标捕获。"""
        try:
            self._check(None, None, observing=True)
        except Takeover:
            # 采集线程可能只将错误文字转交等帧者。保留独立信号直到任务彻底退出。
            self.taken.set()
            raise

    def _check(self, snap, receiver, *, observing):
        """执行与采集共享租约、路由及窗口身份校验。"""
        if (self._closed or self.child != PATHS.work_session or self._vm != getattr(PATHS, "guest", False)
                or self._vm != (sys.argv[1:] == ["--vm-agent"])):
            raise DesktopError("工作桌面本轮输入已结束。")
        if self.taken.is_set():
            raise Takeover("采集期间输入归属已变化。")
        self.permit.check()
        workspace_pipe.assert_child(self.child)
        source = self.source
        h = source.hwnd
        pid, title = d._target(h)
        thread, owner_pid = win32process.GetWindowThreadProcessId(h)
        if (self.options.source is not source or not thread or self._thread not in (None, thread) or owner_pid != pid
                or pid != source.pid or not d.same_title(title, source.title)
                or win32ts.ProcessIdToSessionId(pid) != self.child
                or window_tree.process(pid) != self.owner or d.foreground_root(h) != h
                or gui.IsIconic(h) or not gui.IsWindowEnabled(h) or not gui.IsWindowVisible(h)
                or snap is not None and ((h, pid) != (snap.hwnd, snap.pid) or snap.rect != d._rect(h)
                                        or not d.same_title(title, snap.title))):
            raise Takeover("工作窗口身份、位置或可用状态已变化。")
        self._thread = thread
        route = None
        if self.foreground:
            route = input_focus.current()
            if (not route.known or route.foreground != h or route.menu or route.move
                    or not observing and route.capture and route.capture != receiver
                    or any(x and (not d.within(h, x) or win32process.GetWindowThreadProcessId(x)[1] != pid)
                           for x in (route.keyboard, route.caret, route.capture))):
                raise Takeover("工作桌面焦点不在授权窗口或存在其他输入。")
            if win32api.GetAsyncKeyState(wc.VK_ESCAPE) & 0x8000:
                raise Takeover("工作桌面已停止。")
            watch = self._watch
            if observing:
                if watch is None:
                    raise DesktopError("工作桌面尚未开始监听。")
                if watch.activated:
                    raise Takeover("工作桌面前台曾切换，已停止取景。")
                if route.capture:
                    raise FrameMoved("工作窗口正在捕获指针，请重新取景。")
            elif watch is not None:
                watch.verify()
        self.permit.check()
        if self.guest is not None:
            self.guest.verify()
        if self.taken.is_set():
            raise Takeover("采集期间输入归属已变化。")
        if self._closed:
            raise DesktopError("工作桌面本轮输入已结束。")
        return route

    def component(self, snap, stop, hwnd):
        """前台命中也要检查宿主，不能点击悬浮的其它进程。"""
        self.check(snap)
        if not self.foreground or stop.stop is not self.permit:
            raise DesktopError("工作桌面输入许可不匹配。")
        if (win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid
                or hwnd != snap.hwnd and not d.within(snap.hwnd, hwnd)
                or not gui.IsWindowEnabled(hwnd) or not gui.IsWindowVisible(hwnd)):
            raise Takeover("工作桌面的命中窗口已改变。")


def channel(grant):
    """普通会话只走后台分支。存在错误的工作区许可时禁止切换为其它通道。"""
    binding = getattr(grant, "workspace", None)
    if binding is None:
        if getattr(PATHS, "guest", False) or sys.argv[1:] in (["--workspace-agent"], ["--vm-agent"]):
            raise DesktopError("工作端缺少独立输入许可。")
        return None
    if (type(binding) is not Binding or not binding.foreground or binding._watch is None
            or binding.permit is not grant.stop or binding.source is not grant.options.source
            or not grant.options.visual_explore):
        raise DesktopError("工作桌面输入许可失效。")
    binding.check()
    return binding


def _path(start, end):
    """用实际像素与系统拖动阈值生成轨迹，短路径不重复投递，长路径限制持键时间。"""
    dx, dy = abs(end[0] - start[0]), abs(end[1] - start[1])
    if (dx <= max(4, win32api.GetSystemMetrics(wc.SM_CXDRAG))
            and dy <= max(4, win32api.GetSystemMetrics(wc.SM_CYDRAG))):
        raise DesktopError("目标距离不足以确认拖动，未按下鼠标。")
    size = max(dx, dy)
    count = min(size, 64, max(8, (size + 7) // 8))
    return [tuple(round(a + (b - a) * i / count) for a, b in zip(start, end)) for i in range(1, count + 1)]


def _recipient(snap, hwnd, point):
    """物理落点、客户区和命中窗口要一致。独立弹层出现时即使尚未覆盖落点也须让出。"""
    popup = gui.GetWindow(snap.hwnd, wc.GW_ENABLEDPOPUP)
    thread, pid = win32process.GetWindowThreadProcessId(hwnd)
    left, top, right, bottom = gui.GetClientRect(hwnd)
    x, y = gui.ScreenToClient(hwnd, point)
    if (not thread or pid != snap.pid or not d.within(snap.hwnd, hwnd)
            or popup and popup != snap.hwnd and gui.IsWindowVisible(popup)
            or not (left <= x < right and top <= y < bottom) or not gui.IsWindowVisible(hwnd)
            or not gui.IsWindowEnabled(hwnd) or gui.WindowFromPoint(point) != hwnd):
        raise Takeover("工作桌面指针路径被遮挡或接收窗口已改变。")
    return thread, gui.GetClassName(hwnd), d._rect(hwnd)


def gesture(binding, snap, hwnd, permit, start, end, kind, recheck):
    """指针归工作会话独占。只执行单个已验证的手势，持续检查租约、遮挡和接管。"""
    action = "scroll" if kind in ("scroll_up", "scroll_down") else kind
    if (type(binding) is not Binding or binding._watch is None or permit.stop.workspace is not binding
            or not binding.foreground or permit.stop.stop is not binding.permit
            or action not in binding.gestures or action not in permit.stop.options.visual_gestures
            or kind not in ("click", "drag", "scroll_up", "scroll_down")):
        raise DesktopError("未授权本次独立手势。")
    route = binding.check(snap)
    recipient = _recipient(snap, hwnd, start)
    path = _path(start, end) if kind == "drag" else ()
    stamp, origin = win32api.GetLastInputInfo(), gui.GetCursorPos()

    def guard(point, previous=None, *, held=False):
        """按下前保持原焦点。按下后允许同一组件捕获，不允许中途失去捕获或释放左键。"""
        nonlocal route
        current = binding.check(snap, receiver=hwnd if held else None)
        if (not held and current != route or route.capture and not current.capture
                or current.keyboard not in (route.keyboard, 0, hwnd) or current.caret not in (route.caret, 0, hwnd)
                or action == "scroll" and current.keyboard != hwnd
                or any(bool(win32api.GetAsyncKeyState(key) & 0x8000) != (held and key == wc.VK_LBUTTON)
                       for key in input_focus._BUTTONS)):
            raise Takeover("工作桌面输入归属已变化。")
        route = current
        # 标题沿用 Binding 的作品身份核验。画布首笔可能只为同一作品加上未保存标志。
        if _recipient(snap, hwnd, point) != recipient:
            raise Takeover("工作桌面接收组件的身份或位置已改变。")
        if previous is None:
            if win32api.GetLastInputInfo() != stamp or gui.GetCursorPos() != origin:
                raise Takeover("准备手势期间检测到其它输入。")
        elif gui.GetCursorPos() != previous:
            raise Takeover("工作桌面指针位置已改变。")
        binding.permit.check()
        binding._watch.verify()
        d._checkpoint(permit)

    @contextmanager
    def writing(event=None, *, release=False):
        """每次发送前核实本轮许可。来宾为本次输入填写系统时刻，回读时排除其它时刻。"""
        if not release:
            d._checkpoint(permit)
        with (binding.guest.writing(release) if binding.guest else nullcontext()) as issued:
            if event is not None and issued is not None:
                event.body.mouse.time = issued
            if not release:
                # 等待来宾输入锁、回读时刻期间也可能收到停止。
                if binding.taken.is_set():
                    raise Takeover("采集期间输入归属已变化。")
                d._checkpoint(permit)
            yield

    def move(point):
        """系统限制、缩放或其它操作导致实际位置偏离时不纠偏、不重试。"""
        with writing():
            win32api.SetCursorPos(point)
        if gui.GetCursorPos() != point:
            raise Takeover("工作桌面指针未到达预期位置。")

    guard(start)
    for point in path:
        guard(point)
    permit.before_write(check=lambda: guard(start))
    guard(start)
    moved = monotonic()
    move(start)
    d._checkpoint(permit, .045)
    # 移入触发弹层、候选变动或超过观察的新鲜期时，不按下也不重发。
    recheck()
    guard(start, start)
    if monotonic() - moved > 1.5:
        raise DesktopError("指针定位后的观察已过期，未继续手势。")
    if action == "scroll":
        delta = wc.WHEEL_DELTA if kind == "scroll_up" else -wc.WHEEL_DELTA
        event = d._mouse(wc.MOUSEEVENTF_WHEEL, delta)
        with writing(event):
            d._send(event)
        return

    previous, progress = start, 0
    last_move = monotonic()
    down = False
    try:
        event = d._mouse(wc.MOUSEEVENTF_LEFTDOWN)
        with writing(event):
            d._send(event)
            down = True
        pointer.progress(progress, True)
        for index, point in enumerate(path, 1):
            d._checkpoint(permit, .018)
            guard(point, previous, held=True)
            # 避免调度停顿后突然跨段拖动，或在应用已将长按解释为其它手势后继续移动。
            if monotonic() - last_move > .5:
                raise Takeover("工作桌面拖动中断，已停止移动。")
            last_move = monotonic()
            move(point)
            previous, progress = point, index / len(path)
            pointer.progress(progress, True)
        if path:
            d._checkpoint(permit, .018)
            guard(end, end, held=True)
        if binding.guest:
            # 释放也会推进最近输入时间；先保留按下期间发生接管的证据。
            binding.guest.verify()
    finally:
        # 同一 Windows 进程不能迁移至另一登录会话。撤销及断联也要在原工作会话尝试配对释放。
        if down:
            event = d._mouse(wc.MOUSEEVENTF_LEFTUP)
            with writing(event, release=True):
                d._send(event)
            pointer.progress(progress, False)
