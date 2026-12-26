"""日常面板用 Blender 专窗。复用 TASK-001 的隔离进程，专门检查改选及选回后的旧计划。"""

from contextlib import contextmanager
from math import isclose
from time import monotonic, sleep

from nowtime.adapters.apps.blender import handler, modeling, transforms
from tests.actions import benchmark
from tests.apps.flows import live_blender_tasks as live


CASES = ("BLEND-01", "BLEND-03", "COOP-05", "BLEND-ABA")
CONFLICTS = CASES[2:]


def _base(case_id):
    """争用项共用一对独立网格的出厂场景，只允许测试库中明确选定的任务。"""
    if case_id not in CASES:
        raise ValueError("未知面板 Blender 任务")
    return "COOP-05" if case_id == "BLEND-ABA" else case_id


def cases():
    """模型只接收相同的正式指令，预定的用户干预不进入提示。"""
    library = {t["id"]: t for t in benchmark.library()["tasks"]}
    return [dict(id=case_id, instruction="逐步规划，" + library[_base(case_id)]["instruction"],
                 case={}, expect=library[_base(case_id)]["expect"]) for case_id in CASES]


def check(case_id, values):
    """从原库取几何指标，另查改选、回切、插件提交和视口结果。"""
    if case_id not in CASES or type(values) is not dict:
        return False
    base = _base(case_id)
    expected = next(t["verify"].copy() for t in benchmark.library()["tasks"] if t["id"] == base)
    conflict = case_id in CONFLICTS
    expected.update(范围外写入=False, 物体变化次数=int(not conflict), 视口变化次数=0,
                    已改选=conflict, 已选回=case_id == "BLEND-ABA",
                    插件收到请求=not conflict, 插件确认写入=not conflict,
                    初始可写=True, 已观察改选暂停=conflict, 原授权修订推进=True,
                    末次可写=case_id != "COOP-05")
    if values.keys() != expected.keys():
        return False
    for key, wanted in expected.items():
        actual = values[key]
        if key in {"半径", "高", "绕Z角度", "原物体旋转", "新物体旋转"}:
            if type(actual) not in (float, int) or abs(actual) > 1000 or not isclose(
                    actual, wanted, rel_tol=0, abs_tol=0.00001):
                return False
        elif type(actual) is not type(wanted) or actual != wanted:
            return False
    return True


class PanelScene:
    """只准备和回读当前测试进程。网格与旋转请求一律由真实客户端提交。"""

    def __init__(self, task, case_id):
        """在发令前锁定进程、软件内授权和初始修订，不把测试真值交给面板。"""
        if task.case != _base(case_id):
            raise ValueError("测试场景与当前授权不匹配")
        self.task, self.case_id = task, case_id
        self.hwnd, self.version = task.hwnd, task.version
        self.command = modeling.CYLINDER if case_id == "BLEND-01" else transforms.ROTATE
        self.initial = self.current = self._read()
        if self.initial.paused or self.command not in self.initial.writes:
            raise RuntimeError("未观察到初始可写授权")
        self.paused = None
        self.injected = False

    def source(self):
        """每次经测试进程确认窗口归属和场景未被用户接管。"""
        if self.task.case != _base(self.case_id) or self.task.hwnd != self.hwnd:
            raise RuntimeError("专用窗口授权已经结束")
        return self.task.source()

    def _read(self, after=None):
        """只读等待软件原定时器发布，不调用插件刷新，也不改变面板所见的采样。"""
        source = self.source()
        until = monotonic() + 3
        plugin = handler.Blender()
        while monotonic() < until:
            cap = plugin.inspect(source)
            if cap is not None:
                if after is None:
                    return cap
                if cap.identity != after.identity or cap.revision < after.revision:
                    raise RuntimeError("原测试授权已被替换")
                if cap.revision > after.revision:
                    return cap
            sleep(.025)
        raise TimeoutError("未获得插件授权的新修订")

    def ready(self, frame):
        """核对面板的真实采样与最近一次测试端观察足够新且属于同一授权。"""
        snap = getattr(frame, "snapshot", None)
        return bool(snap and snap.hwnd == self.hwnd and snap.pid == self.task.child.pid
                    and self.current in snap.capabilities)

    def switch_selection(self):
        """仅在争用项模拟一次改选。回切须先观察到原授权确实收回。"""
        if self.case_id not in CONFLICTS or self.injected:
            raise ValueError("未允许改选或已经干预")
        self.injected = True
        if self._read() != self.initial:
            raise RuntimeError("改选前授权已经变化")
        self.task.switch_selection()
        paused = self._read(after=self.initial)
        if not paused.paused or paused.writes:
            raise RuntimeError("改选未收回原对象的写权限")
        self.current = self.paused = paused
        if self.case_id == "BLEND-ABA":
            self.task._send("restore")
            self.current = self._read(after=paused)
            if self.current.paused or self.command not in self.current.writes:
                raise RuntimeError("选回原对象后未见新修订的写权限")

    def verify(self):
        """核对主线程场景读数和同一授权的最终修订，零写入不能替代用户干预证据。"""
        current = self._read()
        reply = self.task._send("daily-read")
        values = reply["values"]
        changed = (current.identity == self.initial.identity and current.revision == reply["revision"]
                   and current.revision > self.initial.revision)
        if self.case_id in CONFLICTS:
            changed = changed and self.injected and current == self.current
        values.update(初始可写=self.command in self.initial.writes, 已观察改选暂停=self.paused is not None,
                      原授权修订推进=changed, 末次可写=self.command in current.writes)
        return values


@contextmanager
def batch():
    """一批一次冷启动。每项单独重置场景、授权和观察，退场继续使用原有校验。"""
    with live.batch() as prepare:
        @contextmanager
        def start(case_id):
            """仅在本项上下文内允许使用当前测试场景。"""
            with prepare(_base(case_id)) as task:
                yield PanelScene(task, case_id)

        yield start


@contextmanager
def fixture(case_id):
    """单项复测先验证编号，不打开未知请求对应的进程。"""
    _base(case_id)
    with batch() as prepare, prepare(case_id) as scene:
        yield scene
