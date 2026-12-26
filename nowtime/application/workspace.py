"""双工作环境中的任务协议。指令只有定稿文字，连接不授予窗口、坐标或工具。"""

from dataclasses import dataclass
from queue import SimpleQueue
from threading import Event, Thread
from time import monotonic

from nowtime.core.observation import DesktopError

HEARTBEAT = .4
TIMEOUT = 3.0
MODES = ("controls", "visual")
_REVIEW = ("takeover", "uncertain")
RESULTS = ("complete", "located", "blocked", "stopped", *_REVIEW)
GESTURES = ("click", "scroll", "drag")


def require(test):
    """任何无法解释的协议状态都终止本次配对。"""
    if not test:
        raise DesktopError("工作桌面状态不一致，已停止派发。")


def _text(value, limit):
    """限制跨桌面的内容和长度，UI 只用纯文本渲染。"""
    return type(value) is str and 0 < len(value) <= limit and bool(value.strip()) and "\0" not in value


@dataclass(frozen=True)
class Scope:
    """目标应用在子会话内选定。仅向主控披露便于核对的授权说明。"""

    title: str
    provider: str
    mode: str
    gestures: tuple[str, ...] = ()

    def __post_init__(self):
        require(_text(self.title, 512) and _text(self.provider, 512) and self.mode in MODES
                and type(self.gestures) is tuple and len(self.gestures) <= len(GESTURES)
                and all(g in GESTURES for g in self.gestures)
                and len(set(self.gestures)) == len(self.gestures)
                and (self.mode == "visual" or not self.gestures))

    def packet(self):
        """不传句柄、配置、历史及任何凭据。"""
        return {"op":"scope", "title":self.title, "provider":self.provider,
                "mode":self.mode, "gestures":list(self.gestures)}

    @classmethod
    def read(cls, data):
        """只接受已定义的作用域字段。"""
        require(type(data) is dict and set(data) == {"op","title","provider","mode","gestures"}
                and data["op"] == "scope" and type(data["gestures"]) is list)
        return cls(data["title"], data["provider"], data["mode"], tuple(data["gestures"]))


class Outbox(SimpleQueue):
    """停止意图比排队中的启动消息优先。单一写入者，编号在同一配对内递增。"""

    def __init__(self):
        super().__init__()
        self.cancelled = 0

    def put(self, item):
        """先更新撤销水位，再入队，通信线程仍需通知子端清除暂存的定稿。"""
        if type(item) is dict and item.get("op") == "stop":
            self.cancelled = item["id"]
        super().put(item)


class Dispatch:
    """主端的状态机。配对、锁定查看器、任务和交还均等待对端确认。"""

    def __init__(self):
        self.state = "pairing"
        self.number = 0
        self.scope = None
        self.last = None
        self.accepted = False

    def arm(self):
        """子会话确认只读，独立来宾核对范围后授权。"""
        require(self.state == "bound")
        self.state = "arming"
        return {"op":"arm"}

    def run(self, words):
        """显式派发一条指令；禁止排队重发。"""
        require(self.state == "idle" and _text(words,4000))
        self.number += 1
        self.accepted = False
        self.last = None
        self.state = "sending"
        return {"op":"run", "id":self.number, "text":words}

    def stop(self):
        """停止请求发出后仍需等待旧执行线程退出。"""
        require(self.state in ("sending","running"))
        self.state = "stopping"
        return {"op":"stop", "id":self.number}

    def release(self):
        """交还后原作用域永久失效。"""
        require(self.state in ("bound","idle","review"))
        self.state = "releasing"
        return {"op":"release"}

    def update(self, data):
        """拒绝迟到、越权、失序和重复的回复。"""
        require(type(data) is dict)
        op = data.get("op")
        if op == "scope":
            require(self.state == "pairing")
            self.scope = Scope.read(data)
            self.state = "bound"
        elif op in ("armed","unready"):
            require(self.state == "arming" and set(data)=={"op"})
            self.state = "idle" if op == "armed" else "bound"
        elif op == "released":
            require(self.state == "releasing" and set(data)=={"op"})
            self.state = "released"
            self.scope = None
        else:
            require(type(data.get("id")) is int and data["id"] == self.number and self.number > 0)
            if op == "accepted":
                require(not self.accepted and self.state in ("sending","stopping") and set(data)=={"op","id"})
                self.accepted = True
                if self.state == "sending":
                    self.state = "running"
                    return {"op":"start", "id":self.number}
                return
            require(op == "done" and self.state in ("running","stopping") and self.accepted
                    and set(data)=={"op","id","result","message","steps"} and data["result"] in RESULTS
                    and _text(data["message"],1600) and type(data["steps"]) is int and 0 <= data["steps"] <= 36)
            self.last = data
            self.state = "review" if data["result"] in _REVIEW else "idle"


class Permit:
    """每轮独立的租约，主控心跳、配对、人工撤销或代次任一失效都不可再使用。"""

    def __init__(self, worker):
        self.worker = worker
        self.cancel = Event()

    def is_set(self):
        """一旦超时立即锁死，迟到心跳不会使旧操作恢复。"""
        if (self.worker.closed or self.worker.stop.is_set() or self.worker.current is not self
                or monotonic() >= self.worker.until):
            self.cancel.set()
        return self.cancel.is_set()

    def wait(self, delay):
        """等待时也检查租约。"""
        return self.is_set() or self.cancel.wait(delay) or self.is_set()

    def check(self):
        """写入临界点重新核对本机连接及作用域。"""
        require(not self.is_set())
        try:
            self.worker.link.check()
        except DesktopError:
            self.cancel.set()
            raise
        require(not self.is_set())


class Worker:
    """子会话控制线程与执行线程分离，阻塞的模型流不能拖住停止处理。"""

    def __init__(self, link, stop, scope, executor):
        self.link, self.stop, self.scope, self.executor = link, stop, scope, executor
        self.until = monotonic() + TIMEOUT
        self.number = self.pulse = 0
        self.current = self.thread = self.staged = None
        self.armed = self.review = self.closed = False
        self.outcomes = SimpleQueue()

    def execute(self, words, permit):
        """回执只在执行函数及其资源回收都退出后发布。"""
        try:
            permit.check()
        except Exception:
            # 任务线程还未触及执行器，此次停止没有提交动作。
            self.outcomes.put(("stopped", "启动前已撤销，未执行。", 0))
            return
        try:
            result, message, steps = self.executor.run(words, permit)
            require(result in RESULTS and _text(message,1600) and type(steps) is int and 0 <= steps <= 36)
        except Exception:
            result, message, steps = "uncertain", "未取得可核实的结果，请先查看工作桌面。", 0
        self.outcomes.put((result, message, steps))

    def collect(self):
        """未决操作阻止后续指令。不会将已受理当成已完成。"""
        if self.thread is None or self.thread.is_alive():
            return
        self.thread.join()
        result, message, steps = self.outcomes.get_nowait()
        self.current.cancel.set()
        self.thread = self.current = None
        self.review = result in _REVIEW
        self.link.send({"op":"done","id":self.number,"result":result,"message":message,"steps":steps})

    def handle(self, data):
        """封闭的双向协议，父端不能指定活动窗口、路径或执行参数。"""
        now = monotonic()
        require(type(data) is dict and not self.closed and now < self.until and not self.stop.is_set())
        op = data.get("op")
        if op == "ping":
            require(set(data) == {"op","n"} and type(data["n"]) is int and data["n"] == self.pulse+1)
            self.pulse += 1
            self.until = now + TIMEOUT
            self.link.send({"op":"alive","n":self.pulse})
        elif op == "arm":
            require(self.pulse and not self.armed and set(data)=={"op"})
            self.armed = bool(self.executor.ready(self.link))
            self.link.send({"op":"armed" if self.armed else "unready"})
        elif op == "release":
            require(self.current is None and set(data)=={"op"})
            self.armed = False
            self.closed = True
            return False
        elif op == "stop":
            require(self.armed and self.number > 0 and set(data)=={"op","id"}
                    and type(data["id"]) is int and data["id"]==self.number)
            if self.current:
                self.current.cancel.set()
            if self.staged is not None:
                self.staged = self.current = None
                self.link.send({"op":"done", "id":self.number, "result":"stopped",
                                "steps":0, "message":"已撤销，未启动执行。"})
        elif op == "start":
            require(self.armed and self.staged is not None and self.current is not None
                    and set(data)=={"op","id"} and type(data["id"]) is int and data["id"]==self.number)
            self.current.check()
            words, self.staged = self.staged, None
            self.thread = Thread(target=self.execute, args=(words, self.current), daemon=False)
            self.thread.start()
        else:
            require(op == "run" and self.armed and not self.review and self.current is None
                    and set(data)=={"op","id","text"} and type(data["id"]) is int
                    and data["id"]==self.number+1 and _text(data["text"],4000))
            self.number += 1
            self.current = Permit(self)
            # 收到定稿并不启动模型。等待用户界面处理受理回执，发送期间的停止优先。
            self.staged = data["text"]
            self.link.send({"op":"accepted","id":self.number})
        return True

    def serve(self):
        """断联只执行撤销和回收，不对另一端宣称安全交还。"""
        require(not self.closed)
        released = False
        try:
            self.link.send(self.scope.packet())
            while not self.stop.is_set():
                require(monotonic() < self.until)
                self.collect()
                data = self.link.receive(.08)
                if data is not None and not self.handle(data):
                    released = True
                    break
        finally:
            # 原连接只允许交还一次。先撤销所有输入，再等旧线程完成释放，不能带走暂存定稿。
            self.closed, self.armed, self.staged = True, False, None
            if self.current:
                self.current.cancel.set()
            if self.thread and self.thread.ident is not None:
                self.thread.join()
            self.thread = self.current = None
            self.executor.close()
        if released and not self.stop.is_set():
            self.link.send({"op":"released"})
            # 对端读取交还回执后会主动断开。不能提前关闭仍有未读数据的管道。
            until = monotonic() + 1
            while not self.stop.is_set() and monotonic() < until:
                try:
                    self.link.check()
                except DesktopError:
                    break
                self.stop.wait(.025)
