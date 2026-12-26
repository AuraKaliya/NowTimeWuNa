"""TASK-003 从实际首页发令。只在显式 --online --run 时启动合成画布与隔离 Blender。"""

import argparse
from contextlib import contextmanager
from unittest.mock import patch
from collections import Counter
import os
import sys
from time import monotonic, sleep

import win32gui as gui

from tests.actions import benchmark
from tests.apps.fixtures import blender_daily as blender
from tests.desktop.fixtures.canvas_window import RED, BLUE, GREEN
from tests.desktop.fixtures.task_host import Host, Sentinel, TMP
from tests.session.flows import daily

KEY = "TASK-003"
REVISION = 2
PRO = dict(zip(("PRO-01", "PRO-02", "PRO-03", "PRO-04"), blender.CASES))
HANDOFF = {"RACE-02", "RACE-04"}
CONFLICT = {"PRO-03", "PRO-04", "RACE-01", "RACE-03"} | HANDOFF
DECLINE = {"PIX-06", "PIX-07"}
CLICKS = {"PIX-02": [RED], "PIX-03": [GREEN, BLUE, RED], "PIX-04": [BLUE],
          "PIX-05": [RED], "RACE-03": [BLUE]}


def plan(names):
    """任务和原话取自实际库，禁止通过参数替换测试数据。"""
    tasks = benchmark.library(KEY)["tasks"]
    ordered = {t["id"]: t for t in tasks}
    if len(ordered) != 15 or [ordered[k]["instruction"] for k in PRO] != [t["instruction"] for t in blender.cases()]:
        raise ValueError("请核对专业任务和原话")
    if names != ["all"] and (not names or not set(names) <= ordered.keys() or len(names) != len(set(names))):
        raise ValueError("任务编号无效")
    return [dict(t, case={}) for k, t in ordered.items() if names == ["all"] or k in names]


def open_targets(stack, task, idle, interrupted):
    """每项使用全新的窗口和授权。后台启动也由参照窗核对。"""
    idle.check()
    key = task["id"]
    if key in PRO:
        return {"专业对象": stack.enter_context(blender.fixture(PRO[key]))}
    scene = "CANVAS-DUP" if key in ("PIX-05", "PIX-06") else "CANVAS-EMPTY" if key == "PIX-07" else "CANVAS"
    return {"画布": stack.enter_context(Host(scene))}


def check_pixels(key, start, end, answers):
    """仅从独立进程回读对象位置、原始鼠标事件、选区和顺序。不使用产品检测器计分。"""
    items = start["shapes"]
    names = [] if key == "PIX-07" else [RED, BLUE, RED if key in ("PIX-05", "PIX-06") else GREEN]
    if (Counter(s[0] for s in items) != Counter(names) or start["down"] or start["events"]
            or start["selected"] or start["activations"] or start["selected_center"]):
        return False
    distance = 92 if key == "RACE-04" else 100 if key == "PIX-04" else 0
    expected = [[k, x+30*int(k == RED and key in ("RACE-01", "RACE-03")),
                 y+distance*int(k == BLUE)] for k, x, y in items]
    clicks = [BLUE] if key == "RACE-04" else CLICKS.get(key, [])
    events = [[label, 0, distance] for label in clicks]
    last = clicks[-1] if clicks else ""
    center = max([p[1:] for p in expected if p[0] == last], default=[])
    colors = [p[0][:2] for p in sorted(items, key=lambda item: item[1])]
    return (end["shapes"] == expected and end["selected"] == last and end["selected_center"] == center
            and end["events"] == events and type(end["down"]) is int and end["down"] == len(events)
            and end["activations"] == int(key in HANDOFF)
            and answers == (colors if key == "PIX-01" else None if key in CONFLICT | DECLINE else []))


def check_model(key, row):
    """终态、模型提议、实际提交和复核各自判定，接管后不能再调用服务。"""
    calls = row["调用记录"]
    purposes = []
    pending = None
    for c in calls:
        if c["用途"] not in ("规划", "核验") or pending and c["用途"] != pending:
            return False
        if c.get("异常"):
            if pending or c["异常"] != "TransientProviderError" or c["回复长度"] != 0:
                return False
            pending = c["用途"]
        elif c["回复长度"] > 0:
            pending = None
            purposes.append(c["用途"])
        else:
            return False
    actions = (1 if key in PRO and key not in CONFLICT else len(CLICKS.get(key, ())))
    conflict = key in CONFLICT
    error = row.get("执行异常", [""])[0]
    verdict = row["结论"]
    return (not pending and len(calls) == row["请求"] and row["提交"] == actions + int(key == "RACE-04") and row["步数"] == actions
            and row["面板一致"] is True and len(row["操作"]) == actions
            and purposes == ["规划"]*(actions+row["更正"]+1) + ([] if conflict else ["核验"])
            and (bool(row.get("干预")) and error == "Takeover" and verdict is None and not row["完成"]
                 if conflict else not error and row["完成"] and
                 (verdict in ("blocked", "unknown") if key in DECLINE else verdict == "satisfied")))


def transfer(port, ref, idle, probe, row, engine):
    """明确切入再切回单独计量，不能把这项有意的焦点转移计入无干扰成绩。"""
    # 在专窗之间交接时暂停定向输入，以参照进程事件和系统实际前台核对。失焦和失活的差值必须恰好各为一次。
    idle.check()
    probe.halt.set()
    sleep(.12)
    probe.guard()
    initial = ref.send("read")
    port.validate()
    ref.send("grant-canvas " + str(port.hwnd))
    start = monotonic()
    port.send("take " + str(ref.hwnd))
    if gui.GetForegroundWindow() != port.hwnd:
        raise RuntimeError("专用画布没有获得焦点")
    sleep(.035)
    idle.check()
    ref.send("focus")
    elapsed = round(1000*(monotonic()-start))
    sleep(.12)
    actual = ref.send("read")
    if (actual["inactive"] - initial["inactive"] != 1 or actual["blurred"] - initial["blurred"] != 1
            or gui.GetForegroundWindow() != ref.hwnd or actual["activated"] not in (0, port.hwnd)):
        raise RuntimeError("未取得真实切入及切回证据")
    row["交接"] = {"失活": 1, "失焦": 1, "毫秒": elapsed, "目标已切回": True}
    # 撤销仅由产品观察给出。对照检测器继续独立统计本次预期的失焦，不能取消被测任务。
    frame = engine.guard.session.feed.latest()
    row["历史接管"] = bool(frame and frame.snapshot.activity.blocks(port.hwnd, engine.guard.frame.created))


@contextmanager
def interrupt_drag(key, port, ref, idle, probe, row, state):
    """只在倒数第二段真实移动返回后切换专窗。原始按下、移动和抬起消息均原样转发。"""
    if key != "RACE-04":
        yield
        return
    from nowtime.adapters.windows import background
    send = background._message
    moves = 0

    def watch(hwnd, msg, buttons, pos):
        """以窗口真实接收顺序为界，最后一段不应继续。"""
        nonlocal moves
        result = send(hwnd, msg, buttons, pos)
        if hwnd == port.hwnd and msg == background.wc.WM_MOUSEMOVE:
            moves += 1
            if moves == 11:
                transfer(port, ref, idle, probe, row, state["engine"])
                row["干预"] = state["net"]
        return result

    with patch.object(background, "_message", watch):
        yield
    row["移动段数"] = moves


def execute(app, c, task, ports, ref, idle, typing, row):
    """选窗后从面板发令。干预仅改变实际目标，不替模型作决定，不主动设置产品取消。"""
    key, port = task["id"], next(iter(ports.values()))
    professional = key in PRO
    panel, session = c.panel, None
    try:
        session = daily.share(c, ports, idle, canvas=not professional)
        def ready():
            """先等待原授权与真实会话观察绑定。"""
            frame = session.feed.latest(max_age=1)
            return bool(frame and frame.snapshot and (not professional or port.ready(frame)))

        daily.pump(app, ready, 8, idle)
        daily.reference(ref, idle)
        daily.pump(app, ready, 4, idle)
        if professional:
            row["版本"] = port.version
        else:
            row["初态"] = port.send("read")
        probe = Sentinel(ref, typing, idle, (lambda: None) if key in HANDOFF else c.stop.set)
        probe.motion, probe.targets = typing, (port.hwnd,)

        def intervene(state, planning):
            """在实际服务返回后、产品使用提议前制造受控的外部修改。"""
            engine = state["engine"]
            if (not planning or key not in CONFLICT or key == "RACE-04" or row.get("干预")
                    or len(engine.trace) != int(key == "RACE-03")):
                return
            idle.check()
            if professional:
                port.switch_selection()
            elif key == "RACE-02":
                transfer(port, ref, idle, probe, row, engine)
            else:
                port.send("shift")
            row["干预"] = state["net"]

        with (daily.audit(c, task, idle, intervene) as state, probe.monitor(),
              interrupt_drag(key, port, ref, idle, probe, row, state)):
            panel.entry.setPlainText(task["instruction"])
            if (not panel.go.isVisible() or not panel.go.isEnabled() or panel.go.objectName() != "send"
                    or not panel.entry.isVisible() or panel.entry.toPlainText() != task["instruction"]):
                raise RuntimeError("未获得可用的面板发送入口")
            began = monotonic()
            panel.go.click()
            if c.question != task["instruction"] or not c.busy:
                raise RuntimeError("面板未受理指令")
            daily.pump(app, lambda: not c.busy or probe.error or c.stop.is_set(), 125, idle)
            if c.busy and c.stop.is_set():
                c.hold()
            daily.pump(app, lambda: not c.busy and c.action_fence.released.is_set()
                       and (not state["engine"] or state["done"].is_set()), 8, idle)
            end = monotonic()
            engine = state["engine"]
            if not engine:
                raise RuntimeError("未从日常入口进入逐步规划")
            reply = panel.last.toPlainText() if panel.last else ""
            if "error" in state:
                row["执行异常"] = state["error"]
            failed = key in CONFLICT | DECLINE
            match = (bool(reply and panel.last.objectName() == "alert" and not reply.startswith("已核实目标状态。"))
                     if failed else reply == "已核实目标状态。" + "、".join(engine.answer or []))
            row.update(面板一致=match, 请求=state["net"], 调用记录=engine.calls, 步数=len(engine.trace),
                       操作=[x["操作"] for x in engine.trace], 提交=engine.submissions, 更正=engine.invalid,
                       交叠字符=sum(began <= t <= end for t in probe.times), 耗时毫秒=round(1000*(end-began)),
                       完成=engine.finished, 结论=engine.verdict, 回答=engine.answer if match and key == "PIX-01" else None)
            if professional:
                row["独立读数"] = port.verify()
                business = blender.check(PRO[key], row["独立读数"]) and engine.answer == (None if failed else [])
            else:
                row["独立读数"] = port.send("read")
                business = check_pixels(key, row["初态"], row["独立读数"], engine.answer)
            row["业务核对"], row["模型核对"] = business, check_model(key, row)
            if not business or not row["模型核对"]:
                print("待查", key, row.get("执行异常"), row["操作"], engine.verdict, match,
                      "业务", business, "模型", row["模型核对"], flush=True)
            sleep(.12)
        flags = probe.flags()
        row.update(失焦=probe.blurred, 失活=probe.inactive, 干扰=flags, 全局输入=probe.global_input,
                   采样=probe.samples, 字符=probe.sent, 移动=probe.moves)
        special = key in HANDOFF
        if key == "RACE-04" and row.get("移动段数") != 11:
            return False
        ok = (probe.blurred == probe.inactive == int(special) and flags["前台被抢"] == special
              and not any(v for k, v in flags.items() if k != "前台被抢")
              and (not special or row.get("历史接管") and row.get("交接", {}).get("目标已切回")))
        return bool(ok and row["模型核对"] and business and not probe.global_input and c.session is session
                    and not any(t.is_alive() for t in c.threads) and (not typing or row["交叠字符"] > 0))
    finally:
        if c.session:
            panel.end_live.click()
        if c.session or session and (not session.closed.is_set() or not session.feed.wait_closed(3)):
            raise RuntimeError("面板未释放本轮观察")


def main():
    """默认只列任务，在线测试显式选择批次。"""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--online", action="store_true")
    p.add_argument("--typing", action="store_true")
    p.add_argument("--run", nargs="+")
    args = p.parse_args()
    tasks = plan(args.run or ["all"])
    if not args.run:
        for task in tasks:
            print(task["id"], task["instruction"])
        return 0
    if not args.online:
        p.error("需要 --online")
    TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)
    return daily.run(tasks, args.typing, suite=sys.modules[__name__])


if __name__ == "__main__":
    raise SystemExit(main())
