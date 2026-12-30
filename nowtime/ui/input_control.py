"""实时协作的人工接管与退出。面板和全局 Esc 共用按键状态。"""

from time import monotonic

import win32gui

from nowtime.adapters.windows import foreground as desktop
from nowtime.adapters.windows.user_input import PhysicalInput
from nowtime.application.actions import dispatch, handover


class ControlMonitor:
    """控制会话的键鼠通知与前台窗口变化由同一个 UI 线程接收。"""

    def __init__(self, owner):
        """创建未启用的检测器，不在启动时接收设备事件。"""
        self.owner = owner
        self.input = PhysicalInput(self.physical_event)
        self.session_id = None
        self.sequence = handover.EscapeSequence()
        self.window = 0

    def open(self):
        """只在明确开启控制期间订阅物理输入。"""
        self.input.start(int(self.owner.panel.winId()))
        self.window = win32gui.GetForegroundWindow()

    def close(self):
        """结束共享即撤销输入监听和本次前台目标。"""
        self.input.close()
        self.window = 0

    def activated(self, hwnd):
        """把获准切换的目标登记为预期前台。"""
        self.window = desktop.foreground_root(hwnd)

    def active(self):
        """手动审批时允许用户移动鼠标到确认按钮。"""
        c = self.owner
        if not dispatch.controlled(c) or handover.paused(c) or c.session.lesson is not None:
            return False
        if c.pending and not dispatch.autonomous(c) and not dispatch.automatic_navigation(c):
            return False
        return c.working or c.busy or bool(c.pending or c.session.worklist
                or c.session.skill_run or (c.native.call and c.native.call.gate.armed))

    def physical_event(self, signal):
        """人工输入优先，面板内打字沿用原有改口流程。"""
        c = self.owner
        if signal in ("esc-down", "esc-up"):
            self.escape_key(signal == "esc-down")
        elif self.active():
            if signal == "key" and win32gui.GetForegroundWindow() == int(c.panel.winId()) and not c.working:
                return
            handover.take_over(c)

    def panel_escape(self, down):
        """控制中由设备按下和释放配对，避免同一次按键被 Qt 和轮询重复计数。"""
        if not self.input.window:
            self.escape_key(down)

    def escape_key(self, down):
        """单按暂停，独立的第二次按下结束当前共享，不跨会话累计。"""
        c = self.owner
        if not c.session or c.modal:
            return
        if self.session_id != c.session.session_id:
            self.session_id = c.session.session_id
            self.sequence = handover.EscapeSequence()
        effect = self.sequence.update(down, monotonic())
        if effect == "end":
            c.disarm()
        elif effect == "pause":
            if dispatch.controlled(c):
                handover.take_over(c)
            else:
                if c.busy or c.working or c.pending:
                    c.hold()
                c.panel.add("再按一次 Esc 结束共享和语音。", "hint")

    def poll(self, down):
        """面板失去焦点时也能退出，非预期切窗时让出控制。"""
        self.panel_escape(down)
        if dispatch.controlled(self.owner):
            current = win32gui.GetForegroundWindow()
            if self.active() and self.window and current and current != self.window:
                handover.take_over(self.owner)
            self.window = current
