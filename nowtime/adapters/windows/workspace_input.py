"""只在已配对本机子会话内使用该会话的前台指针。绝不激活窗口或将输入转到控制台。"""

import sys

import win32api
import win32con as wc
import win32gui as gui
import win32process
import win32ts

from nowtime.adapters.windows import foreground as d, input_focus, window_tree, workspace_pipe
from nowtime.core.observation import DesktopError, Takeover
from nowtime.paths import PATHS


class Binding:
    """在工作端由用户选择一个普通顶层窗口，绑定到本次进程及手势授权。"""

    def __init__(self, options, permit, owner):
        self.child = PATHS.work_session
        self.source = options.source
        self.permit, self.owner = permit, owner
        self.foreground = options.visual_explore
        self.gestures = options.visual_gestures
        if (not self.source or not self.source.hwnd or self.source.follow or self.source.peers
                or self.source.monitor or not options.autonomous or not options.progressive
                or self.source.vision != self.foreground or options.mic or options.native or options.deep):
            raise DesktopError("工作桌面仅允许已单独授权的固定窗口。")
        self.check()

    def check(self, snap=None, *, receiver=None):
        """检查进程出生信息、会话、窗口及路由。前台能力不能借错误配置在主进程中使用。"""
        self.permit.check()
        workspace_pipe.assert_child(self.child)
        source = self.source
        h = source.hwnd
        pid, title = d._target(h)
        if (pid != source.pid or not d.same_title(title, source.title)
                or win32ts.ProcessIdToSessionId(pid) != self.child
                or window_tree.process(pid) != self.owner or d.foreground_root(h) != h
                or gui.IsIconic(h) or not gui.IsWindowEnabled(h) or not gui.IsWindowVisible(h)
                or snap is not None and ((h, pid) != (snap.hwnd, snap.pid) or snap.rect != d._rect(h)
                                        or not d.same_title(title, snap.title))):
            raise Takeover("工作窗口身份、位置或可用状态已变化。")
        if self.foreground:
            route = input_focus.current()
            if (not route.known or route.foreground != h or route.menu or route.move
                    or route.capture and route.capture != receiver
                    or any(x and not (x == h or d.within(h, x))
                           for x in (route.keyboard, route.caret, route.capture))):
                raise Takeover("工作桌面焦点不在授权窗口或存在其他输入。")
            if win32api.GetAsyncKeyState(wc.VK_ESCAPE) & 0x8000:
                raise Takeover("工作桌面已停止。")
        self.permit.check()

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
        if PATHS.work_session is not None and sys.argv[1:] == ["--workspace-agent"]:
            raise DesktopError("工作端缺少独立输入许可。")
        return None
    if (type(binding) is not Binding or not binding.foreground or binding.permit is not grant.stop
            or binding.source is not grant.options.source or not grant.options.visual_explore):
        raise DesktopError("工作桌面输入许可失效。")
    binding.check()
    return binding


def gesture(binding, snap, hwnd, permit, start, end, kind, recheck):
    """指针归工作会话独占。只执行单个已验证的手势，持续检查租约、遮挡和接管。"""
    action = "scroll" if kind in ("scroll_up", "scroll_down") else kind
    if (type(binding) is not Binding or not binding.foreground or action not in binding.gestures
            or kind not in ("click", "drag", "scroll_up", "scroll_down") or permit.stop.stop is not binding.permit):
        raise DesktopError("未授权本次独立手势。")

    def guard(point, *, down=False):
        """按下后只接受本窗口自己的捕获，任何异常都走释放路径。"""
        binding.check(snap, receiver=hwnd if down else None)
        d._guard(snap, point, dragging=down)
        left, top, right, bottom = gui.GetClientRect(hwnd)
        x, y = gui.ScreenToClient(hwnd, point)
        if (not (left <= x < right and top <= y < bottom) or not gui.IsWindowVisible(hwnd)
                or not gui.IsWindowEnabled(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid
                or not d.within(snap.hwnd, hwnd) or gui.WindowFromPoint(point) != hwnd):
            raise Takeover("工作桌面指针路径被遮挡。")

    if kind == "drag":
        path = [tuple(round(a+(b-a)*i/24) for a,b in zip(start,end)) for i in range(1,25)]
        for point in path:
            guard(point)
    guard(start)
    permit.before_write()
    guard(start)
    win32api.SetCursorPos(start)
    d._checkpoint(permit, .045)
    # 移入触发弹层或候选变动时，不按下也不重发。
    recheck()
    guard(start)
    if gui.GetCursorPos() != start:
        raise Takeover("工作桌面指针位置已改变。")
    if action == "scroll":
        delta = wc.WHEEL_DELTA if kind == "scroll_up" else -wc.WHEEL_DELTA
        binding.permit.check()
        d._send(d._mouse(wc.MOUSEEVENTF_WHEEL, delta))
        return
    binding.permit.check()
    d._send(d._mouse(wc.MOUSEEVENTF_LEFTDOWN))
    try:
        if action == "drag":
            previous = start
            for point in path:
                d._checkpoint(permit, .018)
                guard(point, down=True)
                if gui.GetCursorPos() != previous:
                    raise Takeover("工作桌面拖动位置已改变。")
                win32api.SetCursorPos(point)
                previous = point
            d._checkpoint(permit, .018)
            guard(end, down=True)
            if gui.GetCursorPos() != end:
                raise Takeover("工作桌面拖动终点已改变。")
    finally:
        # 同一 Windows 进程不能迁移至另一登录会话。撤销及断联也要在原工作会话尝试配对释放。
        d._send(d._mouse(wc.MOUSEEVENTF_LEFTUP))
