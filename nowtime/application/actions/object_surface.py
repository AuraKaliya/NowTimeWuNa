"""逐步规划中的单窗专业能力。模型不能修改正式指令中的任何操作参数。"""

from dataclasses import replace
from time import monotonic

from nowtime.application.ports.actions import ActionRequest
from nowtime.core.observation import DesktopError, Takeover


def planned_command(text):
    """显式的规划前缀只改变处理入口，其余原话仍由插件完整解析。"""
    words = text.strip()
    if words.startswith(("逐步规划，", "逐步规划：", "逐步规划,", "逐步规划:")):
        return words[5:].strip()
    return None


class ObjectSurface:
    """沿用单次专业计划和插件回执，在模型等待期间持续绑定原选区与版本。"""

    window_input = False

    def __init__(self, snap, words, objects):
        """只有明确要求规划、已获写授权且插件完整解析的单一动作才能入菜单。"""
        self.hwnd, self.snapshot, self.objects = snap.hwnd, snap, objects
        plan = objects.parse_final(snap, words)
        if not plan or not plan.direct or not plan.object_action or len(snap.capabilities) != 1:
            raise DesktopError("请单独指定一个已授权的专业操作。")
        self.cap, = snap.capabilities
        if self.cap.yielded or self.cap.paused or plan.action["type"] not in self.cap.writes:
            raise Takeover("原授权没有可用的写权限，请先核对软件内的选择。")
        self.plan, self.result = plan, None
        self.attempted = False

    def _sample(self):
        """重新查询软件端状态，不能借用观察线程的过期版本。"""
        caps = self.objects.observe(self.snapshot)
        if len(caps) != 1 or caps[0].identity != self.cap.identity or caps[0].paused or caps[0].yielded:
            raise Takeover("软件授权或选区已改变，已让出操作。")
        return caps[0]

    def validate(self):
        """曾切换再恢复同一物体也属于接管。"""
        if self._sample() != self.cap:
            raise Takeover("软件对象已被修改，已停止旧计划，请核对当前选择。")

    def observe(self):
        """只暴露插件声明的公开状态、动作摘要和已核实回执。"""
        return {"状态": self.cap.state, "操作结果": self.result or "尚未执行",
                "actions": [] if self.attempted else [{"id": "execute", "label": self.plan.summary}]}

    def authorize(self, key, value):
        """参数只来自用户原始定稿，模型仅能选一次菜单。"""
        if self.attempted or key != "execute" or value:
            raise ValueError("专业操作不可追加参数或重复执行。")

    def perform(self, key, value, stop):
        """在同一提交许可下完成对象重绑、软件端操作及新版本回读。"""
        self.authorize(key, value)
        self.validate()
        fresh = replace(self.snapshot, created=monotonic(), capabilities=(self.cap,))
        bound = self.objects.bind(ActionRequest(self.plan, True), fresh)
        stop.check(stop.frame)
        self.attempted = True
        result = self.objects.execute(ActionRequest(bound, True), stop.ctx)
        if result.effect != "已满足" or result.submission != "已受理" or not result.message:
            raise DesktopError("专业操作尚未核实，请先检查软件中的结果。")
        stop.check(stop.frame)
        current = self._sample()
        if current.version != self.cap.version or current.revision != self.cap.revision + 1:
            raise Takeover("无法核对操作后的对象修订，已保留现场。")
        self.cap, self.result = current, result.message

    def verify_answer(self, values):
        """完成必须以插件的真实写入回执为依据。"""
        if not self.result or values:
            raise ValueError("尚未核实授权的专业操作。")
