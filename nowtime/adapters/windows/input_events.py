"""补足观察帧之间的 Win32 输入归属变化。只接收指定进程的窗口事件。"""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import replace
from threading import Event, Lock, Thread
from time import monotonic

import win32api
import win32con as wc
import win32event
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d
from nowtime.core.observation import Activity, DesktopError, Group

FOREGROUND = wc.EVENT_SYSTEM_FOREGROUND
FOCUS = wc.EVENT_OBJECT_FOCUS
# Windows SDK WinUser.h 的 UIA 拖放及输入法事件，pywin32 暂未导出。
DRAG_START, DRAG_CANCEL, DRAG_COMPLETE = 0x8021, 0x8022, 0x8023
DRAG_ENTER, DRAG_LEAVE, DRAG_DROPPED = 0x8024, 0x8025, 0x8026
IME_SHOW, IME_HIDE, IME_CHANGE = 0x8027, 0x8028, 0x8029
_HOLD = {IME_SHOW: "输入法", DRAG_START: "拖放来源", DRAG_ENTER: "拖放落点"}
_END = {IME_HIDE: "输入法", DRAG_CANCEL: "拖放来源", DRAG_COMPLETE: "拖放来源",
        DRAG_LEAVE: "拖放落点", DRAG_DROPPED: "拖放落点"}
STARTS = {FOREGROUND, wc.EVENT_SYSTEM_MENUSTART, wc.EVENT_SYSTEM_MENUPOPUPSTART,
          wc.EVENT_SYSTEM_CAPTURESTART, wc.EVENT_SYSTEM_MOVESIZESTART, wc.EVENT_SYSTEM_DRAGDROPSTART}
RANGES = ((FOREGROUND, wc.EVENT_SYSTEM_MOVESIZESTART),
          (wc.EVENT_SYSTEM_DRAGDROPSTART, wc.EVENT_SYSTEM_DRAGDROPSTART),
          (FOCUS, FOCUS), (DRAG_START, IME_CHANGE))

_callback = c.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
_user = c.WinDLL("user32", use_last_error=True)
_listen = _user.SetWinEventHook
_listen.argtypes = (w.DWORD, w.DWORD, w.HMODULE, _callback, w.DWORD, w.DWORD, w.DWORD)
_listen.restype = w.HANDLE
_release = _user.UnhookWinEvent
_release.argtypes = (w.HANDLE,)
_release.restype = w.BOOL
_ancestor = _user.GetAncestor
_ancestor.argtypes = (w.HWND, w.UINT)
_ancestor.restype = w.HWND

_tracking = Lock()
_active = set()


def belongs(root, hwnd):
    """所属弹窗也会占用原窗口。这个判断只用于让出，不能用于扩大操作范围。"""
    return bool(hwnd and (d.within(root, hwnd) or _ancestor(hwnd, wc.GA_ROOTOWNER) == root))


def _pid(hwnd):
    """只核对进程归属，零进程号会变成全局订阅，必须拒绝。"""
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    if not 0 < pid <= 0xffffffff:
        raise DesktopError("无法核对输入事件的目标进程。")
    return pid


def _inside(stamp, start, finish):
    """WinEvent 与 GetTickCount 共用 DWORD 时基，允许回绕，不对消息前后放宽时间。"""
    return (stamp is not None and start is not None and finish is not None
            and ((stamp-start) & 0xffffffff) <= ((finish-start) & 0xffffffff) <= 500)


class Capture:
    """暂存一次已提交点击的系统捕获通知。未能配对时仍按接管处理。"""

    def __init__(self, tracker, target, hwnd, thread):
        """消息接收者必须是实际 HWND，不能用同一进程、父窗或所有者替代。"""
        self.tracker, self.target, self.hwnd, self.thread = tracker, target, hwnd, thread
        self.begin = win32api.GetTickCount()
        self.start = self.end = None
        self.invalid = False
        self.ready = Event()
        self.resolved = Event()

    def receive(self, event, hwnd, obj, child, thread, stamp):
        """只推迟一对同序通知。其它窗口或其它事件仍由原订阅即时处理。"""
        if hwnd != self.hwnd:
            return False
        if (self.invalid or obj or child or thread != self.thread or not stamp
                or ((stamp-self.begin) & 0xffffffff) > 950):
            self.invalid = True
        elif event == wc.EVENT_SYSTEM_CAPTURESTART and self.start is None:
            self.start = stamp
            return True
        elif event == wc.EVENT_SYSTEM_CAPTUREEND and self.start is not None and self.end is None:
            self.end = stamp
        else:
            self.invalid = True
        self.ready.set()
        return not self.invalid

    def active(self):
        """异步等待期间只允许本轮的捕获通知，切回、失效或其它占用立即中止。"""
        with self.tracker._lock:
            return (self.tracker._capture is self and not self.invalid and not self.tracker._held
                    and not self.tracker._failed.is_set() and not self.tracker._stop.is_set())

    def before_up(self):
        """标记实际投递抬起的边界。同一时钟刻内提前到达的释放也不能替代本次回执。"""
        with self.tracker._lock:
            if self.end is not None:
                self.invalid = True
            return win32api.GetTickCount()

    def paired(self, releasing):
        """中断后只核对队列已处理一对通知，不能据此认定动作成功。"""
        with self.tracker._lock:
            now = win32api.GetTickCount()
            return (not self.invalid and _inside(self.start, self.begin, now)
                    and _inside(self.end, self.start, now) and _inside(self.end, releasing, now))

    def resolve(self, down, releasing, up, valid, held):
        """超时即停止认领，不设迟到豁免期。"""
        with self.tracker._lock:
            self.tracker._capture = None
            self.resolved.set()
            if (valid and held and not self.invalid and not self.tracker._failed.is_set()
                    and not self.tracker._stop.is_set() and _inside(self.start, self.begin, down)
                    and _inside(self.end, releasing, up)):
                return True
            if self.start is not None or held:
                self.tracker._entered[self.target] = monotonic()
            return False


def listener(hwnd):
    """同一授权范围内仅允许一个单窗共享核对点击，多个订阅并存时不猜测来源。"""
    with _tracking:
        found = [watch for watch in _active if any(d.within(h, hwnd) for h in watch._roots)]
    return found[0] if len(found) == 1 and len(found[0]._roots) == 1 else None


class Visits:
    """单次固定窗口共享持有的接管时间。没有按键、文字、光标轨迹或其它窗口历史。"""

    def __init__(self, source, stop, current):
        """校验选择的进程，并按物理宿主识别嵌入窗口的焦点。"""
        self._roots = {}
        self._pids = set()
        for window in (source, *source.peers):
            if _pid(window.hwnd) != window.pid:
                raise DesktopError("输入事件的目标窗口已改变，请重新共享。")
            root = d.foreground_root(window.hwnd)
            self._roots[window.hwnd] = root
            self._pids.update((window.pid, _pid(root)))
        self._current = current
        self._pid = source.pid
        self._capture = None
        self._stop = stop
        self._lock = Lock()
        self._entered = {}
        self._held = {}
        self._ready = Event()
        self._failed = Event()
        self._wake = win32event.CreateEvent(None, True, False, None)
        self._thread = Thread(target=self._pump, name="Window input events", daemon=True)

    def begin_capture(self, hwnd, thread, pid):
        """仅在已授权单窗的实际写入边界登记一次，重入时两次都不能认领。"""
        with self._lock:
            if self._capture:
                self._capture.invalid = True
                return None
            target = next(iter(self._roots))
            if (pid != self._pid or not thread or not d.within(target, hwnd)
                    or self._stop.is_set() or self._failed.is_set() or self._held):
                return None
            self._capture = Capture(self, target, hwnd, thread)
            return self._capture

    def conflict(self):
        """直接采样看见接管或未知路由，即使通知还未送达也撤销单窗旧计划。"""
        with self._lock:
            if self._capture:
                self._capture.invalid = True
                self._capture.ready.set()
            for target in self._roots:
                self._entered[target] = monotonic()

    def notice(self, event, hwnd):
        """输入开始即记入时间。短暂切回只解除占用，不抹去已发生的接管。"""
        if not hwnd:
            return
        if event in _END:
            # 拖入和拖出由接收目标发出，与持有捕获的来源窗口不同。
            # HWND 销毁后可能已无法反查所有者，用开始通知时绑定的接收者配对。
            with self._lock:
                self._held = {key: owner for key, owner in self._held.items()
                              if key[1] != _END[event] or owner != hwnd}
            if event != DRAG_DROPPED:
                return
        if event not in STARTS and event not in _HOLD and event not in (FOCUS, IME_CHANGE, DRAG_DROPPED):
            return
        for target, root in self._roots.items():
            if not belongs(root, hwnd):
                continue
            if event == FOCUS:
                # CDP 等也可触发逻辑焦点事件，只有真实输入路由指向本窗口才算占用。
                route = self._current()
                if route.known and not any(belongs(root, h) for h, _ in route.owners()):
                    continue
            with self._lock:
                self._entered[target] = monotonic()
                if self._capture:
                    self._capture.invalid = True
                    self._capture.ready.set()
                if event in _HOLD:
                    self._held[target, _HOLD[event]] = hwnd

    def merge(self, snapshot, activity, *, sampling=True):
        """在采样和最新帧读取时都合入事件。历史独立于当前窗口是否仍被占用。"""
        if self._failed.is_set():
            return Activity(False, entered=activity.entered)
        if sampling:
            # 采样线程尚未发布帧，允许短暂等待本次点击核验结束，避免把中间状态写进下一帧。
            # 已发布帧的权限检查不等待，下面立即按未知处理。
            with self._lock:
                pending = self._capture
            if pending and pending.start is not None:
                pending.resolved.wait(.06)
        with self._lock:
            if self._capture and self._capture.start is not None:
                # 捕获尚未归因时不能凭已发布的旧帧授权另一项动作。
                activity = replace(activity, known=False)
            if not self._entered:
                return activity
            entered = dict(activity.entered)
            for target, at in self._entered.items():
                entered[target] = max(at, entered.get(target, 0))
            held = tuple(self._held)
        occupancy = dict(activity.occupied)
        controls = set(activity.controls)
        for target, label in held:
            if label not in occupancy.get(target, ""):
                occupancy[target] = (occupancy[target] + "、" if target in occupancy else "") + label
            if isinstance(snapshot, Group):
                controls.update(i for i, (slot, _) in enumerate(snapshot.owners, 1)
                                if snapshot.clients[slot].hwnd == target)
            elif snapshot.hwnd == target:
                controls.update(range(1, len(snapshot.controls) + 1))
        return Activity(activity.known, tuple(occupancy.items()), tuple(sorted(controls)), tuple(entered.items()))

    def apply(self, frame):
        """即使取到的还是上一帧，也不能在用户切入后沿用旧授权。"""
        snap = frame.snapshot
        if not snap or not snap.activity:
            return frame
        merged = self.merge(snap, snap.activity, sampling=False)
        return frame if merged == snap.activity else replace(frame, snapshot=replace(snap, activity=merged))

    def _receive(self, hook, event, hwnd, obj, child, thread, stamp):
        """回调不读取无障碍对象内容，发生异常立即使输入归属失效。"""
        try:
            if event in (wc.EVENT_SYSTEM_CAPTURESTART, wc.EVENT_SYSTEM_CAPTUREEND):
                with self._lock:
                    if self._capture and self._capture.receive(event, hwnd, obj, child, thread, stamp):
                        return
            self.notice(event, hwnd)
        except Exception:
            self._failed.set()

    def _pump(self):
        """观察线程可能阻塞在截图或 UIA。单独在此线程订阅、分发和注销。"""
        callback = _callback(self._receive)
        handles = []
        try:
            for pid in self._pids:
                for start, end in RANGES:
                    hook = _listen(start, end, None, callback, pid, 0, wc.WINEVENT_OUTOFCONTEXT)
                    if not hook:
                        raise DesktopError("无法订阅目标窗口的输入事件。")
                    handles.append(hook)
            self._ready.set()
            while not self._stop.is_set() and not self._failed.is_set():
                if gui.PumpWaitingMessages():
                    self._failed.set()
                    break
                if win32event.MsgWaitForMultipleObjects((self._wake,), False, 80, wc.QS_ALLINPUT) == 0:
                    break
        except Exception:
            self._failed.set()
        finally:
            for handle in reversed(handles):
                if not _release(handle):
                    self._failed.set()
            self._ready.set()

    def __enter__(self):
        """在授权首帧发布前完成订阅，拒绝用不完整的输入记录启动。"""
        self._thread.start()
        if not self._ready.wait(2) or self._failed.is_set():
            self.close()
            raise DesktopError("无法确认目标窗口的输入变化，未开始自主操作。")
        with _tracking:
            _active.add(self)
        return self

    def close(self):
        """结束共享时唤醒消息线程，等它完成退订再释放唤醒句柄。"""
        with _tracking:
            _active.discard(self)
        with self._lock:
            if self._capture:
                self._capture.invalid = True
                self._capture.ready.set()
        win32event.SetEvent(self._wake)
        self._thread.join()
        self._wake.Close()

    def __exit__(self, *_):
        """退出和异常使用相同的清理路径。"""
        self.close()
