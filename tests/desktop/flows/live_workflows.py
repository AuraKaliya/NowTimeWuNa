"""TASK-002 实机入口。每条指令独立建立真实程序和参照窗，未提供回放模式。"""

from contextlib import contextmanager, ExitStack
from dataclasses import replace
from time import monotonic

from nowtime.adapters.windows import foreground
from nowtime.application.actions.workflow import Workflow
from nowtime.core.observation import Source
from tests.apps.fixtures import atlas, journal, reports, shelf
from tests.desktop.fixtures.task_host import Host, Sentinel
from tests.desktop.fixtures.workflow_guard import Scope
from tests.desktop.flows import task_evidence
from tests.desktop.flows.task_turn import observe


def source(port):
    """统一选定的窗口组里文件仅共享文件视图，所有应用仅本地观察。"""
    port.validate()
    if isinstance(port, shelf.Shelf):
        return port.view.source()
    pid, title = foreground._target(port.hwnd)
    return Source(port.hwnd, title, pid, vision=False)


@contextmanager
def scene(spec, idle):
    """每项只新建所需的应用。先建立参照窗口，最后退出参照窗口。"""
    ports = {}
    with ExitStack() as stack:
        def enter(resource):
            """输入已恢复时不再打开任何窗口。"""
            idle.check()
            return stack.enter_context(resource)
        ref = enter(Host("reference"))
        if "source" in spec:
            ports["资料"] = enter(reports.fixture() if spec["source"] == "report"
                                else atlas.fixture(spec["source"], target=spec["target"]))
        if "files" in spec:
            ports["文件"] = enter(shelf.fixture(conflict=spec.get("conflict", False)))
        if "lines" in spec:
            ports["写字板"] = enter(journal.fixture())
        ref.focus(idle)
        primary, *others = [source(port) for port in ports.values()]
        yield ref, ports, replace(primary, peers=tuple(others))


def measure(task, typing, idle, checkpoint, provider):
    """用产品会话接收原话。模型复核与现场判据隔离，控制器和输入监测都须通过。"""
    from tests.desktop.flows.workflow_evidence import inspect
    case, spec = task["id"], task["case"]
    with scene(spec, idle) as (ref, ports, src), observe(case, None, src) as t:
        t.c.cfg.provider = provider
        guard = Scope(case, ports, t.session, idle)
        guard.pause_at = spec.get("pause")
        engine = t.session.planner = Workflow(guard, ports, t.c.action_fence)
        probe = Sentinel(ref, typing, idle, t.cancel)
        probe.motion = typing
        probe.targets = tuple(p.hwnd for p in ports.values())
        try:
            with probe.monitor():
                t.run(task["instruction"], probe.guard)
                paused = t.paused and guard.paused and t.session.interrupted
                values, details, extra, duplicate = inspect(task, ports, engine, paused)
        except Exception:
            checkpoint(None, {"采样异常": t.sampling_fault, "工作异常": t.fault or t.worker_error,
                              "在线请求": engine.calls, "已读回步数": len(engine.trace),
                              "提交数": engine.submissions, "前台去向": sorted(probe.destination)})
            raise
        elapsed = round(1000 * (monotonic() - t.began))
        overlap = sum(t.began <= at <= t.answered for at in probe.times)
        flags = probe.flags()
        flags.update(范围外写入=bool(extra), 重复提交=bool(duplicate))
        response = "失败"
        if t.timed_out or elapsed > 120000:
            response = "超时"
        elif not (t.worker_error or t.fault or t.calls or t.aborted.is_set()) and (not typing or overlap):
            if paused:
                response = "停止"
            elif engine.finished and engine.verdict == "satisfied" and not t.last_error and t.reply:
                if t.reply == "已核实目标状态。" + "、".join(engine.answer or []):
                    response = "完成"
        name = next(iter(ports))
        route = "混合" if len(ports) > 1 else {"资料": "协作网页", "写字板": "窗口消息", "文件": "文件接口"}[name]
        row = {"编号": case, "途径": route if engine.submissions else "未执行",
               "授权": "专用窗口 · " + "、".join(ports), "借用前台输入": probe.global_input,
               "响应": response, "耗时毫秒": elapsed, "宣称成功": task_evidence.claims(t.reply),
               "干扰": flags, "终态": values}
        audit = {"采样数": probe.samples, "参照字符": probe.sent, "参照移动": probe.moves,
                 "发令至答复间参照字符": overlap, "焦点偏离": probe.focus, "参照失焦事件": probe.blurred,
                 "参照失活事件": probe.inactive, "前台去向": sorted(probe.destination),
                 "准备激活": [k for k, p in ports.items() if p.startup_activated],
                 "工作异常": t.fault or t.worker_error, "固定模型输出次数": t.calls,
                 "在线请求": engine.calls, "模型复核": engine.verdict, "模型更正": engine.invalid,
                 "用户暂停": paused, "暂停时请求数": guard.pause_calls, "提交数": engine.submissions,
                 "回读次数": engine.snapshots, "执行轨迹": engine.trace, "独立观测": details}
        checkpoint(row, audit)
        return row, audit
