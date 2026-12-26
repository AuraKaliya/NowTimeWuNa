"""从真实面板和共享对话框发令。默认只看计划，显式 --online --run 才能开窗或请求服务。"""

import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from tests.desktop.fixtures.task_host import Host, Idle, Interrupted, ROOT, Sentinel, TMP, compile_host
from tests.desktop.flows import live_tasks, workflow_evidence
from tests.session.flows import daily_review


EXTRA = daily_review.extra()


def plan(names):
    """完整轮次由扩展库原话与两项陌生应用任务组成，不使用指令模板替换。"""
    tasks = EXTRA + live_tasks.plan(["all"], "TASK-002")
    if names == ["all"]:
        return tasks
    selected = [t for t in tasks if t["id"] in names]
    if len(selected) != len(names) or not selected:
        raise ValueError("无效或重复的任务编号。")
    return selected


def pump(app, condition, timeout, idle):
    """在 Qt 线程上等待界面和后台任务，出现真实输入立即停下。"""
    end = monotonic() + timeout
    while True:
        idle.check()
        app.processEvents()
        if condition():
            return
        if monotonic() >= end:
            raise TimeoutError("面板状态未在期限内就绪。")
        sleep(.013)


def select(combo, hwnd):
    """使用真实枚举得到的候选，按专用窗口身份选择。"""
    rows = [i for i in range(1, combo.count()) if combo.itemData(i) and combo.itemData(i)[0] == hwnd]
    if len(rows) != 1:
        raise RuntimeError("专用窗口未出现在选择器中。")
    combo.setCurrentIndex(rows[0])


def share(c, ports, idle, *, canvas=False):
    """从实时协作按钮进入模态对话框。只选择本次创建的窗口与控件文字。"""
    from PySide6.QtCore import QTimer
    from nowtime.ui.dialogs import LivePicker
    from nowtime.application.ports import observation
    handles = [p.view.hwnd if k == "文件" else p.hwnd for k, p in ports.items()]
    errors = []
    original = observation.list_sources

    def sources():
        """把真实列表限于专用进程。未出现在真实列表中的句柄不能补入。"""
        return [(h, title) for h, title in original() if h in handles]

    def choose():
        """保留首次默认只读的断言，不直接设置会话或控制器。"""
        dlg = c.modal
        try:
            idle.check()
            if not isinstance(dlg, LivePicker) or not dlg.isVisible():
                raise RuntimeError("没有进入实时协作页面。")
            select(dlg.source, handles[0])
            if dlg.mode.currentIndex() or dlg.voice.isChecked() or dlg.alerts.isChecked():
                raise RuntimeError("初态不符合测试授权。")
            if dlg.images.isChecked():
                dlg.images.click()
            dlg.mode.setCurrentIndex(3)
            for combo, handle in zip(dlg.peers, handles[1:]):
                select(combo, handle)
            if (not dlg.planning() or not dlg.progressive.isChecked() or dlg.images.isChecked()
                    or not dlg.ok.isEnabled() or not dlg.progressive.isVisible()):
                raise RuntimeError("逐步规划或共享配置未生效。")
            if canvas:
                if not dlg.canvas.isVisible() or dlg.canvas.isChecked():
                    raise RuntimeError("画布授权没有按默认关闭显示")
                dlg.canvas.click()
            dlg.ok.click()
            if dlg.isVisible():
                raise RuntimeError("共享对话框未接受配置。")
        except Exception as exc:
            errors.append(exc)
            if dlg:
                dlg.reject()

    if not c.panel.cooperate.isVisible():
        if not c.panel.fresh.isVisible() or not c.panel.fresh.isEnabled():
            raise RuntimeError("无法从可见按钮返回首页。")
        c.panel.fresh.click()
    if not c.panel.cooperate.isVisible() or not c.panel.cooperate.isEnabled():
        raise RuntimeError("首页实时协作入口不可用。")
    with patch.object(observation, "list_sources", sources):
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(choose)
        timer.start(160)
        try:
            c.panel.cooperate.click()
        finally:
            timer.stop()
    if errors:
        raise errors[0]
    s = c.session
    if (not s or s.options.canvas != canvas or not s.options.progressive or s.planner is not None or s.options.mic or s.source.vision
            or [w.hwnd for w in (s.source, *s.source.peers)] != handles):
        raise RuntimeError("共享窗口绑定或模型路径不符。")
    return s


@contextmanager
def audit(c, task, idle, intervene=None, *, meter=None, single_window=False):
    """只记录网络调用、真实执行轨迹和暂停时刻。不代答、不改模型参数或授权。"""
    from nowtime.application.actions import control_intent, daily, workflow
    from nowtime.adapters.models import compatible, tool_calls
    begin, stream, step = workflow.Workflow.plan, compatible.stream, daily.Grant.checkpoint
    interpret = control_intent.Intake.interpret
    session = c.session
    intake = None
    binding = None
    pause = task["case"].get("pause")
    state = {"net": 0, "engine": None, "preflight": [], "pause": None, "at": Event(), "done": Event()}

    def prepare(reader, provider):
        """只在已授权的普通单窗记录正式入口创建的解释器，不向其提供答案或控件。"""
        nonlocal intake, binding
        if (not single_window or binding is not None or state["engine"] or reader.calls
                or reader.guard.session is not session or c.session is not session
                or reader.guard.words != task["instruction"]):
            raise AssertionError("前置解释未绑定本轮普通单窗")
        intake, binding = reader, reader.guard
        try:
            return interpret(reader, provider)
        finally:
            intake = None
            # 限额拒绝发生在发送之前。只记录已预留且实际进入传输的调用。
            state["preflight"] = _records(reader.calls[:state["net"]])

    def observe(engine, *args, **kwargs):
        """保留生产入口实际创建的规划器供动作后检查，不向会话注入任何规划器。"""
        if (state["engine"] or engine.guard.session is not session or c.session is not session
                or single_window and (intake is not None or engine.guard is not binding)):
            raise AssertionError("逐步规划器与本轮单次授权不符。")
        state["engine"] = engine
        try:
            return begin(engine, *args, **kwargs)
        except Exception as exc:
            import traceback
            state["error"] = [type(exc).__name__, [(Path(t.filename).name, t.lineno)
                                                    for t in traceback.extract_tb(exc.__traceback__)[-6:]]]
            raise
        finally:
            state["done"].set()

    def allowed(provider, messages, stop):
        """只允许当前授权的纯文本协议发往真实官方服务，不记录请求或回复原文。"""
        idle.check()
        engine = state["engine"]
        if (c.session is not session or provider != tool_calls.FLASH or stop.is_set() or len(messages) != 2
                or not isinstance(messages[1]["content"], str)):
            raise AssertionError("请求不满足本轮出站授权")
        prompt = messages[0]["content"]
        data = json.loads(messages[1]["content"], object_pairs_hook=daily_review._unique)
        if engine is None:
            # 只有绑定的解释器能开启前置阶段，两次请求均只能携带同一句用户原文。
            if (intake is None or stop is not binding or prompt not in intake.planning + intake.reviewing
                    or any(set(message) != {"role", "content"} for message in messages)
                    or [message["role"] for message in messages] != ["system", "user"]
                    or data != {"用户原话": task["instruction"]}):
                raise AssertionError("前置请求包含未授权内容")
        elif (session is not engine.guard.session or prompt not in workflow.Workflow.planning + workflow.Workflow.reviewing
              or data["用户原话"] != task["instruction"]):
            raise AssertionError("规划请求不满足本轮出站授权")
        if meter is not None:
            meter.reserve()
        state["net"] += 1
        yield from stream(provider, messages, stop)
        if intervene and engine is not None:
            intervene(state, prompt == workflow.STEP)

    def barrier(guard, index, stop, post):
        """仅暂停用例在已核实的步骤与下一请求之间给真实停止按钮留出点击时间。"""
        step(guard, index, stop, post)
        if pause and index == pause:
            state["pause"] = state["net"]
            state["at"].set()
            if not stop.wait(3):
                raise TimeoutError("面板暂停未到达执行线程。")

    with patch.object(control_intent.Intake, "interpret", prepare), \
            patch.object(workflow.Workflow, "plan", observe), patch.object(compatible, "stream", allowed), \
            patch.object(daily.Grant, "checkpoint", barrier):
        try:
            yield state
        finally:
            # 中止先撤销，再等待实际退出。目标与出站限制都必须活到最后一个线程退出。
            if c.busy:
                c.stop.set()
                c.hold()
            stopped = monotonic() + 8
            while any(t.is_alive() for t in c.threads) or not c.action_fence.released.is_set():
                if monotonic() >= stopped:
                    raise Interrupted("执行线程未退出，保留测试目标。")
                for worker in tuple(c.threads):
                    worker.join(.02)
                sleep(.01)


def _records(calls):
    """只投影协议规定的调用元数据，禁止直接持久化请求对象、响应或被测标签。"""
    return [{key: call[key] for key in ("用途", "耗时毫秒", "回复长度", "异常") if key in call}
            for call in calls]


def startup(ref, idle, typing, open_target):
    """对开窗前后的前台接收者、失活事件、定向输入、指针和剪贴板连续计量。"""
    interrupted = Event()
    probe = Sentinel(ref, typing, idle, interrupted.set)
    probe.motion = typing
    with probe.monitor():
        target = open_target(interrupted)
        sleep(.23)
    result = {"失活": probe.inactive, "失焦": probe.blurred, "采样": probe.samples, "字符": probe.sent,
              "移动": probe.moves, "干扰": probe.flags(), "全局输入": probe.global_input, "中止": interrupted.is_set()}
    return target, result


def open_targets(stack, task, idle, interrupted):
    """授权只有新建专窗和合成数据，退出交给各自夹具。"""
    from tests.apps.fixtures import atlas, reports, shelf, journal
    spec = task["case"]
    def check():
        """一旦失焦，不再打开后续窗口。"""
        idle.check()
        if interrupted.is_set():
            raise Interrupted("前一窗口影响了前台输入。")

    ports = {}
    check()
    if task["id"].startswith("DISC-"):
        ports["窗口"] = stack.enter_context(Host("EXPLORE"))
    if "source" in spec:
        check()
        ports["资料"] = stack.enter_context(reports.fixture() if spec["source"] == "report"
                                            else atlas.fixture(spec["source"], target=spec["target"]))
    if "files" in spec:
        check()
        ports["文件"] = stack.enter_context(shelf.fixture(spec.get("conflict", False)))
    if "lines" in spec:
        check()
        ports["写字板"] = stack.enter_context(journal.fixture())
    return ports


def check_wpf(task, host, reply, trace):
    """由独立应用返回实际导航路径、随机编号、选中值和写入次数。"""
    state = host.send("read")
    write = task["id"] == "DISC-02"
    routed = [step["操作"] for step in trace if step["应用"] == "窗口"]
    ok = (state["order"] == ("CW" if write else "") and len(routed) == (5 if write else 3)
          and all(title in step for title, step in zip(state["path"], routed))
          and (not write or "勾选" in routed[3] and "输入" in routed[4])
          and state["path"] == ["项目目录", "松岭", "正式版"] and not state["wrong"]
          and state["writes"] == state["changes"] == int(write) and state["checked"] == write
          and state["text"] == ("复核完毕" if write else "") and not state["activations"]
          and reply == "已核实目标状态。" + state["code"])
    return ok, state


def reference(ref, idle):
    """仅在测试准备期间从当前面板交给自己创建的参照进程。测量中绝不切回。"""
    import ctypes
    import win32gui
    import win32process
    idle.check()
    ref.validate()
    front = win32gui.GetForegroundWindow()
    if front and win32process.GetWindowThreadProcessId(front)[1] == os.getpid():
        if not ctypes.windll.user32.AllowSetForegroundWindow(ref.pid):
            raise Interrupted("未能授权专用参照窗。")
    ref.focus(idle)


def execute(app, c, task, ports, ref, idle, typing, row, *, meter=None):
    """用户在对话框确认后，回到前台参照窗。通过面板发送键和红色暂停键发令。"""
    from tests.session.flows import daily_checks
    panel = c.panel
    s = None
    try:
        s = share(c, ports, idle)
        pump(app, lambda: s.feed.latest(max_age=1) is not None or not c.session, 8, idle)
        if not c.session:
            raise RuntimeError("首次采样失败。")
        reference(ref, idle)
        pump(app, lambda: s.feed.latest(max_age=.5) is not None, 3, idle)
        probe = Sentinel(ref, typing, idle, lambda: c.stop.set())
        probe.motion = typing
        probe.targets = tuple(p.hwnd for p in ports.values())
        single = set(ports) == {"窗口"}
        with audit(c, task, idle, meter=meter, single_window=single) as state, probe.monitor():
            panel.entry.setPlainText(task["instruction"])
            if (not panel.go.isVisible() or not panel.go.isEnabled() or panel.go.objectName() != "send"
                    or not panel.entry.isVisible() or panel.entry.toPlainText() != task["instruction"]):
                raise RuntimeError("发送框状态不正确")
            began = monotonic()
            panel.go.click()
            if c.question != task["instruction"] or not c.busy:
                raise RuntimeError("面板未受理指令")
            # 普通单窗在原有规划时限之前另有前置解释时限。
            pump(app, lambda: not c.busy or state["at"].is_set() or probe.error or c.stop.is_set(),
                 125 + (54 if single else 0), idle)
            if c.busy and c.stop.is_set():
                c.hold()
            if state["at"].is_set():
                if not panel.go.isVisible() or not panel.go.isEnabled() or panel.go.objectName() != "stop":
                    raise RuntimeError("未显示停止按钮。")
                panel.go.click()
            pump(app, lambda: not c.busy and c.action_fence.released.is_set()
                 and (not state["engine"] or state["done"].is_set()), 8, idle)
            end = monotonic()
            engine = state["engine"]
            paused = bool(c.session is s and s.interrupted and state["at"].is_set() and c.stop.is_set()
                          and state["pause"] == state["net"])
            if "error" in state:
                row["执行异常"] = state["error"]
                print("执行异常", row["执行异常"], flush=True)
            trace = engine.trace if engine else []
            reply = panel.last.toPlainText() if panel.last else ""
            if single:
                ok, details = check_wpf(task, ports["窗口"], reply, trace)
            else:
                ok, details = daily_checks.verify(task, ports, trace, reply, paused)
            if engine:
                planned, reviewed = workflow_evidence._requests(engine, task["case"].get("pause"), paused)
            else:
                planned = reviewed = False
            calls = _records(engine.calls) if engine else []
            overlap = sum(began <= at <= end for at in probe.times)
            row.update(业务核对=ok, 独立读数=details, 模型规划=planned, 复核=reviewed, 暂停=paused,
                       前置调用=state["preflight"], 只读翻页=engine.page_reads if engine else 0,
                       请求=state["net"], 调用记录=calls, 暂停时请求=state["pause"], 步数=len(trace),
                       提交=engine.submissions if engine else 0, 更正=engine.invalid if engine else 0,
                       步骤=[(r["应用"], r["操作"]) for r in trace], 耗时毫秒=round((end-began)*1000),
                       交叠字符=overlap, 答复一致=bool(ok and reply.startswith("已核实目标状态。")) if not paused else None)
            row["核对耗时毫秒"] = round((monotonic()-end)*1000)
            if not (ok and planned and reviewed):
                # 面板提示可能包含错误原文，只输出判定与面板类别。
                print(task["id"], "判定", ok, planned, reviewed, "步骤", row["步骤"], "面板类型",
                      panel.last.objectName() if panel.last else "空", flush=True)
            sleep(.11)
        row.update(采样=probe.samples, 字符=probe.sent, 移动=probe.moves, 失焦=probe.blurred,
                   失活=probe.inactive, 干扰=probe.flags(), 全局输入=probe.global_input)
        return bool(ok and planned and reviewed and c.session is s and not c.busy
                    and not any(probe.flags().values()) and not probe.global_input
                    and (not typing or overlap and probe.sent == probe.moves)
                    and len(calls) + len(state["preflight"]) == state["net"]
                    and not any(t.is_alive() for t in c.threads))
    finally:
        if "probe" in locals() and "state" in locals():
            row.update(采样=probe.samples, 字符=probe.sent, 移动=probe.moves, 失焦=probe.blurred,
                       失活=probe.inactive, 干扰=probe.flags(), 全局输入=probe.global_input, 请求=state["net"])
            if probe.error or probe.global_input or any(probe.flags().values()):
                import win32gui
                import win32process
                focus = ref.send("read").get("focus_to", 0)
                dest = ("无" if not focus else "参照窗" if focus == ref.hwnd else "目标" if focus in probe.targets
                        else "已关闭" if not win32gui.IsWindow(focus)
                        else "本程序" if win32process.GetWindowThreadProcessId(focus)[1] == os.getpid() else "其他")
                row["焦点去向"] = dest
                print("输入监测", probe.flags(), probe.global_input, sorted(probe.destination), dest, flush=True)
        s = s or c.session
        if c.session:
            panel.end_live.click()
        if c.session or s and (not s.closed.is_set() or not s.feed.wait_closed(3)):
            raise RuntimeError("面板结束共享后未释放采样器。")


def clean_start(record):
    """不能用退场后恢复焦点或计时前切回来抵消启动时的失活。"""
    return (not any(record["干扰"].values()) and not record["失焦"] and not record["失活"]
            and not record["全局输入"] and not record["中止"])


def run(tasks, typing, *, suite=None, meter=None):
    """每个批次启动一次真实桌宠，每项都从面板选择新的专用窗口。"""
    from nowtime.adapters.models import compatible, tool_calls
    from nowtime.adapters.settings import Settings
    from nowtime.bootstrap import create_application
    from nowtime.ui.controller import Companion
    from nowtime.ui.pet import live2d
    from nowtime.paths import PATHS
    from PySide6.QtCore import QLockFile
    from nowtime.adapters.apps.browser.session import close_all

    idle = Idle(preparing_reference=True)
    cfg = Settings.load()
    if cfg.provider != tool_calls.FLASH:
        raise RuntimeError("当前未选择许可范围内的官方 Flash 服务。")
    compatible.check_credentials(cfg.provider)
    cfg = Settings(profiles=[cfg.provider], read_aloud=False)
    report = {"构建": live_tasks.build_id(), "模型": cfg.provider.model, "并发": typing,
              "计划": [t["id"] for t in tasks], "任务": [], "已退出": False}
    if suite:
        report["专项"] = suite.KEY
        report["修订"] = suite.REVISION
    else:
        report["调用协议"] = daily_review.CALL_PROTOCOL
    folder = ROOT / "build" / ("visual-runs" if suite else "daily-runs") / (meter.ref if meter else uuid4().hex)
    if meter:
        if not daily_review._BUILD.fullmatch(report["构建"]):
            raise RuntimeError("面板计划构建已变更")
        meter.attach(report)
    folder.mkdir(parents=True)
    print(folder.relative_to(ROOT), flush=True)

    def persist():
        """故障现场保留在本轮脱敏记录，禁止覆写其他轮次。"""
        (folder/"实测.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")

    persist()
    compile_host()
    app = create_application()
    lock = QLockFile(str(PATHS.cache / "tmp" / "nowtime.lock"))
    if not lock.tryLock(100):
        raise RuntimeError("已有实例，不运行。")
    live2d.enableLog(False)
    live2d.init()
    c = None
    try:
        with Host("reference") as ref:
            reference(ref, idle)
            idle.preparing_reference = False
            idle.check()

            def launch(interrupted):
                """首次调用走产品相同的图形初始化和界面构造。"""
                nonlocal c
                if interrupted.is_set():
                    raise Interrupted("准备期间输入变化")
                c = Companion(cfg, prefs_path=folder/"测试偏好.json")
                # 短暂检查遗漏过首次显示约六秒后的失焦，持续覆盖整个延迟窗口。
                until = monotonic() + 7
                pump(app, lambda: c.panel.isVisible() and monotonic() > until, 14, idle)
                return c

            _, report["面板启动"] = startup(ref, idle, typing, launch)
            print("面板启动", report["面板启动"], flush=True)
            if not clean_start(report["面板启动"]):
                return 2
            for task in tasks:
                if meter and not meter.available():
                    return 2
                row = {"编号": task["id"], "通过": False, "请求": 0}
                report["任务"].append(row)
                with ExitStack() as stack:
                    idle.check()
                    if report["任务"][:-1]:
                        reference(ref, idle)
                    prepare = suite.open_targets if suite else open_targets
                    ports, row["启动"] = startup(ref, idle, typing, lambda event: prepare(stack, task, idle, event))
                    if not clean_start(row["启动"]):
                        print(task["id"], "开窗干扰", row["启动"], flush=True)
                        return 2
                    try:
                        perform = suite.execute if suite else execute
                        ok = perform(app, c, task, ports, ref, idle, typing, row, meter=meter)
                        release = monotonic()
                    except BaseException:
                        if not c.action_fence.released.is_set() or any(t.is_alive() for t in c.threads):
                            stack.pop_all()
                            row["退出异常"] = True
                        raise
                row["目标释放毫秒"] = round((monotonic()-release)*1000)
                if meter and meter.blocked:
                    return 2
                row["通过"] = ok
                persist()
                print(task["id"], "通过" if ok else "未通过", row["步数"], row["请求"], row["耗时毫秒"], flush=True)
                expected = suite and task["id"] in suite.HANDOFF and ok
                if row["全局输入"] or (not expected and any(row["干扰"].values())):
                    return 2
                # 统一运行器遇到失败即停止扩大发令，保留其余计划项为未执行。
                if meter and not ok:
                    return 1
        return int(not all(row["通过"] for row in report["任务"]))
    except Exception as exc:
        nodes = []
        node = exc.__traceback__
        while node:
            nodes.append((Path(node.tb_frame.f_code.co_filename).name, node.tb_lineno))
            node = node.tb_next
        report["中止"] = [type(exc).__name__, nodes[-7:]]
        print(report["中止"], flush=True)
        return 2
    finally:
        release = monotonic()
        try:
            if c:
                c.close()
            close_all()
            if c and (c.session or any(t.is_alive() for t in c.threads) or not c.action_fence.released.is_set()):
                raise Interrupted("测试批次仍有执行资源未退出。")
            lock.unlock()
            report["已退出"] = True
        except Exception:
            report["退出异常"] = True
            raise
        finally:
            report["面板释放毫秒"] = round((monotonic()-release)*1000)
            persist()


def main():
    """默认不运行。实测需要当前用户许可、专用模型和连续空闲。"""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--online", action="store_true")
    p.add_argument("--run", nargs="+", metavar="ID")
    p.add_argument("--typing", action="store_true")
    args = p.parse_args()
    tasks = plan(args.run or ["all"])
    if not args.run:
        if args.online or args.typing:
            p.error("需要 --run")
        for task in tasks:
            print(task["id"], task["instruction"])
        return 0
    if not args.online:
        p.error("使用真实窗口和服务需要 --online")
    TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)
    return run(tasks, args.typing)


if __name__ == "__main__":
    raise SystemExit(main())
