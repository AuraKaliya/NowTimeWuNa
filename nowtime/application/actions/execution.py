"""单次动作提交、嵌套工作回收和路由。"""

from dataclasses import replace
from threading import Event, Lock
from time import monotonic

from nowtime.application.ports.actions import ActionResult, Match
from nowtime.core.observation import DesktopError, Reobserve


class ActionFence:
    """取消上一轮后保留实际执行的独占权，直到全部资源退出。"""

    def __init__(self):
        """初始没有在途动作。"""
        self.released = Event()
        self.finished_at = 0.0
        self.released.set()
        self._lock = Lock()
        self._owner = None
        self.last = None

    def start(self, action_id=None):
        """在同一把锁内检查并登记唯一执行者。"""
        with self._lock:
            if not self.released.is_set():
                raise DesktopError("前一步尚未结束。")
            self._owner = action_id
            self.released.clear()

    def finish(self, result=None):
        """只接收本次执行的退出信号，保留迟到动作的真实结果。"""
        with self._lock:
            if self.released.is_set() or self._owner != getattr(result, "action_id", None):
                return False
            self.last = result
            self.finished_at = monotonic()
            self.released.set()
            return True


class ExecutionContext:
    """一次提交许可。子任务可以晚于调用方返回，仍归原动作。"""

    def __init__(self, action_id, stop, post, *, collaboration=None, validate=None):
        """限定可用的停止信号、动作标识及进度回调。"""
        self.action_id, self.stop, self.post = action_id, stop, post
        self.collaboration = collaboration
        self._validate = validate
        self.on_commit = None
        self._lock = Lock()
        self.submission = "未发出"
        self._children = []
        self._partial = ""

    def commit(self):
        """在资源线程最终校验后占用一次许可，取消不能撤销已提交事实。"""
        if self._validate and not self.stop.is_set():
            self._validate()
        with self._lock:
            if self.stop.is_set() or self.submission != "未发出":
                raise DesktopError("本步已取消或已经提交。")
            self.submission = "可能已发出"
            if self.collaboration:
                self.collaboration.submitted(self.action_id)
            if self.on_commit:
                self.on_commit()

    def is_set(self):
        """供原有输入路径即时读取停止信号。"""
        return self.stop.is_set()

    def wait(self, timeout=None):
        """沿用原有的可取消等待。"""
        return self.stop.wait(timeout)

    def before_write(self):
        """由独占资源的同一线程按顺序执行本步底层输入。"""
        if self.submission == "未发出":
            self.commit()
        elif self.stop.is_set():
            raise DesktopError("当前动作已停止。")

    def follow(self, future):
        """登记浏览器线程中的实际工作。"""
        self._children.append(future)

    def drain(self):
        """等待仍在运行的子任务退出，取消失败绝不等于退出。"""
        for child in self._children:
            try:
                child.result()
            except Exception:
                # 原调用方已经报告失败，回收不改变原判定。
                pass

    def progress_verified(self, count, total):
        """保存实际回读的增量数，发送次数和移动轨迹均不能用作证据。"""
        if self.submission != "未发出" and 0 < count <= total:
            self._partial = f"已核实 {count}/{total} 个增量。" if count < total else ""

    def accepted(self, message="", *, verified=False):
        """区分接口已受理与对象实际生效。"""
        if self.submission == "未发出" and not verified:
            raise DesktopError("没有取得动作提交依据。")
        if self.submission != "未发出":
            self.submission = "已受理"
        if self._partial and not verified:
            return ActionResult(self.action_id, self.submission, "部分生效", self._partial + "其余效果未确认，已暂停。")
        return ActionResult(self.action_id, self.submission, "已满足" if verified else "未核实", message)

    def failed(self, error):
        """保留提交边界，未知结果不得自动重发。"""
        detail = str(error) if isinstance(error, DesktopError) else "操作未完成，请核对当前状态。"
        if self.submission != "未发出":
            detail += " 本步已尝试提交，未重复操作。"
        recovery = error.reason if self.submission == "未发出" and isinstance(error, Reobserve) else ""
        effect = "部分生效" if self._partial else "未核实"
        return ActionResult(self.action_id, self.submission, effect, error=self._partial + detail, recovery=recovery)


class ActionDispatcher:
    """同一目录处理本机、模型和原生工具的单步动作。"""

    def __init__(self, handlers, describe, preview, prepare, *, plugins=()):
        """登记专用处理器，通用处理器放在最后。"""
        self.handlers = tuple(handlers)
        from nowtime.application.actions.extensions import Objects

        self.objects = Objects(plugins)
        self._describe, self._preview, self.prepare = describe, preview, prepare

    def describe(self, snapshot, action):
        """仅对装配阶段已登记的对象命令使用专有校验。"""
        if self.objects.recognizes(action):
            return self.objects.describe(snapshot, action)
        return self._describe(snapshot, action)

    def preview(self, plan):
        """无坐标命令仅展示动作说明。"""
        return (None, "") if plan.object_action else self._preview(plan)

    def resolve_local(self, frame, text):
        """只解析已定稿的本机指令，有歧义时让业务端直接报告。"""
        from nowtime.application.actions.worklist import checklist
        from nowtime.application.actions.evidence import advice_only

        if advice_only(text):
            return None

        if batch := checklist(frame, text):
            return batch
        if plan := self.objects.parse(frame, text):
            return plan
        for handler in self.handlers:
            parse = getattr(handler, "parse_final", None)
            if parse and (plan := parse(frame, text)):
                return plan
        return None

    def propose(self, plan, autonomous):
        """按授权模式应用业务专属的提议转换。"""
        if self.objects.recognizes(plan.action):
            if not autonomous:
                raise DesktopError("专业软件操作需明确开启自主操作。")
            plugin = self.objects.commands.get(plan.action["type"])
            if plan.action["type"] in getattr(plugin, "local_commands", ()):
                raise DesktopError("该操作须由用户明确指定，请直接说明目标和参数。")
            return replace(plan, object_action=True)
        if autonomous:
            for handler in self.handlers:
                convert = getattr(handler, "convert", None)
                if convert:
                    plan = convert(plan)
        return plan

    def select(self, request):
        """按原始画面认领，一旦认领不得回退为通用输入。"""
        if request.plan.object_action or self.objects.recognizes(request.plan.action):
            if not request.autonomous or not request.plan.object_action:
                raise DesktopError("未授权的专业软件操作。")
            return self.objects
        for handler in self.handlers:
            match = handler.match(request, request.plan.snapshot)
            if match == Match.MISS:
                continue
            if match == Match.BLOCKED or request.plan.action["type"] not in handler.capabilities():
                raise DesktopError("该目标不支持此操作，请核对当前画面。")
            return handler
        raise DesktopError("未找到适用的动作处理器。")

    def bind(self, request, snapshot):
        """更新帧内位置，保留同一动作及审批身份。"""
        handler = self.select(request)
        plan = handler.bind(request, snapshot)
        if plan.action_id != request.plan.action_id:
            raise DesktopError("动作身份已变化。")
        return handler, replace(request, plan=plan)
