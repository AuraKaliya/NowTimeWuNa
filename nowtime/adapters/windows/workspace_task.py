"""工作桌面只在有明确派发时采样。复用日常规划、操作与独立结果核验。"""

from time import monotonic

import pywintypes
import win32event

from nowtime.adapters.windows import input_focus
from nowtime.adapters.windows.workspace_input import Binding
from nowtime.application.actions import daily
from nowtime.application.actions.execution import ActionFence
from nowtime.application.ports.observation import open_feed
from nowtime.application.session import Session
from nowtime.core.observation import DesktopError, Takeover


class Receipts(ActionFence):
    """计数只认实际动作的本机回读。动作结果和整条指令的结果分开。"""

    def __init__(self):
        super().__init__()
        self.steps = 0
        self.unknown = False
        self.reply = None

    def finish(self, result=None):
        """不接受重复或迟到的提交回执。"""
        if not super().finish(result):
            return False
        if result and result.submission != "未发出":
            if result.effect == "已满足":
                self.steps += 1
            else:
                self.unknown = True
        return True

    def post(self, kind, value):
        """不跨桌面转发原图、坐标、候选对象、模型原始输出或异常。"""
        if kind == "result":
            self.reply = ("complete", value[:1500])
        elif kind == "visual_result":
            self.reply = ("located", value[0][:1500])
        elif kind == "error":
            self.reply = ("blocked", "尚未核实全部要求，请查看工作桌面并检查目标或授权。")

    def outcome(self, permit, pending):
        """取消不抹除已确认的步骤，未决写入在重新配对前禁止派发。"""
        if pending or self.unknown or not self.released.is_set():
            return "uncertain", "操作可能已发出。请先交还并核对现场，不会重发。", self.steps
        if permit.is_set():
            return "stopped", "已停止。此前已生效的步骤仍保留。", self.steps
        if self.reply is None:
            return "blocked", "未核实目标。请检查模型配置、授权和窗口状态。", self.steps
        return (*self.reply, self.steps)


class Executor:
    """同一配对保留协作约束；只在指令有效期内持有观察器。"""

    def __init__(self, options, owner, settings):
        self.options, self.owner, self.provider = options, owner, settings.provider
        self.session = self._input = None

    def ready(self, link):
        """只读锁定后重新核对目标。错误摆放可以回到设置纠正，无需试发任务。"""
        try:
            binding = Binding(self.options, link, self.owner)
            if not binding.foreground:
                input_focus.require_background(binding.source.hwnd)
            # 与查看器的设置入口互斥。即使旧任务断线后仍在收尾，恢复连接也不能提前取得交互。
            name = rf"Global\NowTime.Workspace.Input.{binding.child}"
            handle = win32event.CreateMutex(None, False, name)
            try:
                acquired = win32event.WaitForSingleObject(handle, 0)
                if acquired == win32event.WAIT_ABANDONED:
                    # 意外退出的上一任持有者没有确认交还。释放内核移交的所有权，再请用户复核。
                    win32event.ReleaseMutex(handle)
                    return False
                if acquired != win32event.WAIT_OBJECT_0:
                    return False
                self._input = handle
                return True
            finally:
                if self._input is not handle:
                    handle.Close()
        except (DesktopError, OSError, pywintypes.error):
            return False

    def run(self, words, permit):
        """工作端不接收远端句柄或自定义工具。每次重新取帧，只有核验通过才报完成。"""
        receipts = Receipts()
        if self._input is None:
            return "blocked", "尚未取得工作桌面输入权。", 0
        try:
            binding = Binding(self.options, permit, self.owner)
            if self.session is None:
                self.session = Session(self.options, lambda *_: None)
            s = self.session
            if s.feed is None:
                s.feed = open_feed(s.source, s.receive)
            s.begin(words)
            # 接管检测仍启用。工作端不隐式连接专业对象、浏览器或文件系统工具。
            s.feed.inspect_objects(None)
            binding.check()
            s.feed.start()
            latest = s.frame_for_turn(permit, monotonic(), receipts)
            if latest:
                frame, _ = latest
                binding.check(frame.snapshot)
                daily.run(s, self.provider, frame, words, permit, receipts.post, receipts, workspace=binding)
                binding.check(frame.snapshot)
        except Takeover:
            receipts.reply = ("blocked", "已让出窗口。请交还并重新核对目标，再配对。")
        except (DesktopError, ValueError, OSError, RuntimeError):
            receipts.reply = None
        finally:
            if self.session and self.session.feed:
                feed = self.session.feed
                feed.close()
                while not feed.wait_closed(.25):
                    # 回执前等到采样和输入监听真实退出。配对线程仍能处理心跳和停止。
                    pass
                self.session.feed = None
        pending = self.session and self.session.collaboration.book.pending
        return receipts.outcome(permit, pending)

    def close(self):
        """由配对线程在所有任务退出后清空会话。"""
        try:
            if self.session:
                self.session.close()
                self.session = None
        finally:
            if self._input is not None:
                handle, self._input = self._input, None
                try:
                    win32event.ReleaseMutex(handle)
                finally:
                    handle.Close()
