"""只记录主动示范期间用户选择的业务状态。不监听全局输入，不持久化原始观察。"""

from time import monotonic, perf_counter

from nowtime.application.actions.worklist import Checkbox
from nowtime.application.ports.registry import resolve
from nowtime.application.routines import Routine
from nowtime.application.skills import controls, library, run
from nowtime.application.skills.options import Display
from nowtime.core.observation import DesktopError


class Lesson:
    """同一授权内的有限示范。捕获中断、缺帧、重名和不连续的示范事件均须重来。"""

    def __init__(self, snap):
        self.started = self.last = snap.created
        self.items = []
        if not snap.capabilities:
            self.kind = "controls"
            self.state = controls.capture(snap)
            return
        if len(snap.capabilities) != 1:
            raise DesktopError("请单独共享支持示范的专业软件窗口。")
        cap, = snap.capabilities
        self.plugin = next((p for p in resolve("actions").objects.plugins if p.name == cap.provider
                            and getattr(p, "teaching", None)), None)
        if not self.plugin or cap.paused or cap.yielded:
            raise DesktopError("请先在软件端开启可示范的共享。")
        self.kind = self.plugin.teaching
        if self.kind == "geometry" and not any(k in self.plugin.local_commands and k in self.plugin.reusable
                                                for k in cap.writes):
            raise DesktopError("请在 Blender 视口中单独选择允许新增基础物体。")
        self.key = (snap.hwnd, snap.pid, cap.identity, cap.provider, cap.version, cap.unit_scale)
        self.armed = perf_counter()
        self.serial = cap.example[0] if cap.example else 0
        self.state = self._checks(snap) if self.kind == "checkbox" else {}
        if self.kind == "checkbox" and not self.state:
            raise DesktopError("当前页面没有可明确核实的普通显示选项。")

    def _checks(self, snap):
        """仅发现已经能安全重绑的显示选项。临时身份不会进入技能。"""
        found = {}
        for node in snap.controls:
            if node.role == 50002:
                try:
                    identity, checked, _ = Checkbox.locate(snap, node.name)
                    found[node.name] = (identity, checked)
                except DesktopError:
                    continue
        return found

    def observe(self, snap):
        """按采样顺序提炼状态；同一个采样中多项一起变动不猜顺序。"""
        if (snap.created < self.last or snap.created - self.last > 2
                or snap.created - self.started > 300):
            raise DesktopError("示范超时或观察不连续，未保存。")
        self.last = snap.created
        if self.kind == "controls":
            self.state = controls.learn(self.state, snap, self.items)
            self._limit()
            return
        if len(snap.capabilities) != 1:
            raise DesktopError("示范所需的插件已断开。")
        cap, = snap.capabilities
        if self.key != (snap.hwnd, snap.pid, cap.identity, cap.provider, cap.version, cap.unit_scale):
            raise DesktopError("软件身份、版本或单位已改变，已丢弃示范。")
        if self.kind == "geometry":
            if not cap.example or cap.example[0] == self.serial:
                return
            if len(cap.example) != 4 or cap.example[3] <= self.armed:
                raise DesktopError("示范已过期或早于本次开始时间，请重新示范。")
            serial, key, values, _ = cap.example
            if serial != self.serial + 1 or key not in cap.writes or cap.paused:
                raise DesktopError("形体示范不连续或软件尚未就绪，请逐个示范。")
            self.serial = serial
            self.items.append(Routine(key, cap.version, self.plugin.knowledge.edition, cap.unit_scale, values))
        else:
            seen = self._checks(snap)
            if seen.keys() != self.state.keys() or any(v[0] != self.state[k][0] for k, v in seen.items()):
                raise DesktopError("示范目标已改变或不再唯一，未保存。")
            changes = [k for k, v in seen.items() if v != self.state[k]]
            if not changes:
                return
            if len(changes) != 1:
                raise DesktopError("同时有多项变化，无法核实先后次序。")
            name, = changes
            if any(step.label == name for step in self.items):
                raise DesktopError("同一选项重复改变，请重新示范最终目标。")
            self.items.append(Display(cap.provider, cap.version, self.plugin.knowledge.edition, name, seen[name][1]))
            self.state = seen
        self._limit()

    def _limit(self):
        """所有示范使用相同的长度约束。"""
        if len(self.items) > library.STEPS:
            raise DesktopError("示范超过八步，未保存。请分段示范。")

    def draft(self):
        """示范是未经运行验证的草案，只能交给用户审阅。"""
        if not self.items:
            raise DesktopError("还没有核实到受支持的变化，未保存。")
        return library.decode(library.Skill("示范草案", tuple(self.items), "示范").export())


def command(owner, text):
    """只从手动任务菜单开始。整个期间关闭自动提醒和提前导航。"""
    s = owner.session
    if not s or s.closed.is_set():
        return
    try:
        if text == "我来教你":
            if s.lesson or owner.busy or owner.pending or owner.working or owner.modal or owner.near or s.navigation.attempt:
                raise DesktopError("请先结束正在进行的任务或示范。")
            lesson = Lesson(run.current(owner))
            s.navigation.enabled = False
            s.silence()
            owner.supersede_voice()
            if owner.deep and owner.deep.analysis:
                owner.deep.analysis.cancel()
            s.lesson = lesson
            cue = ("请在 Blender 侧栏点「向乌娜示范选中形体的参数」。" if lesson.kind == "geometry"
                   else "请逐个调值、展开折叠或勾选。连续调值取末次观察，结束后请核对。" if lesson.kind == "controls"
                   else "请依次改变可见的普通显示选项，每步等到出现记录提示。")
            owner.panel.add("示范中，仅在本机暂存已授权的变化。" + cue + "完成后点「任务 → 结束示范」。", "hint")
        elif s.lesson:
            lesson, s.lesson = s.lesson, None
            owner.supersede_voice()
            if text == "结束示范":
                lesson.observe(run.current(owner))
                item = lesson.draft()
                owner.open_skills((item, item, "本次示范，请先审阅再保存或运行。"))
            else:
                owner.panel.add("示范已丢弃。", "hint")
        else:
            raise DesktopError("没有正在进行的示范。")
    except DesktopError as exc:
        owner.panel.add(str(exc), "hint")
    owner.refresh()


def tick(owner, frame):
    """只在显式开启的窗口采样。状态缺失时宁可丢弃，不合并不明记录。"""
    s = owner.session
    lesson = s.lesson
    try:
        if monotonic() - lesson.last > 2:
            raise DesktopError("示范观察中断，已丢弃。")
        if not frame:
            return
        if not s.owns(frame.snapshot):
            raise DesktopError("示范窗口已改变，未保存。")
        old = len(lesson.items)
        lesson.observe(frame.snapshot)
        if len(lesson.items) != old:
            owner.panel.add(f"示范第 {old+1} 步 · " + lesson.items[-1].describe(), "hint")
    except DesktopError as exc:
        s.lesson = None
        owner.supersede_voice()
        owner.panel.add(str(exc), "alert")
        owner.refresh()
