"""显式授权的联网实测。只给内置服务发送固定设计要求、合成观察和独立渲染。"""

import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Event
from time import monotonic, perf_counter
from types import SimpleNamespace

from nowtime.adapters.apps.blender import features, handler
from nowtime.adapters.models.compatible import PRESETS
from nowtime.application.actions.worklist import Worklist
from nowtime.application.collaboration import Collaboration
from nowtime.application.conversation import turns
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, Frame, Snapshot

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests/apps/fixtures/blender_features.py"
MODEL = PRESETS[0]
CASES = {
    "cup": ("请在当前3D游标处设计一只简洁的带柄茶杯。口沿稍微外撇，杯身中空有底，"
            "一侧有便于握持的圆润弧形把手。尺寸和比例由你设计，保留原有物体，做成可分件调整的展示模型。",
            "只把刚才把手向外伸出的距离增加20%，接点高度、粗细、杯身和其余物体都不变。"),
    "vase": ("请在当前3D游标处制作一件细颈花瓶展示模型。下腹饱满，向上收成细颈，瓶口略外翻，"
             "内部中空且有底，无附加装饰。由你设计尺寸，不动原有物体。",),
    "twin": ("请用当前3D游标做一个双耳陶罐展示模型，有底、有敞开的内腔，罐身两侧各有一个圆弧形小耳，"
             "一个朝X正方向，一个朝X负方向。保留既有物体，尺寸自行设计。",
             "只将朝X正方向的小耳向外伸出的距离增大20%，不改变另一个耳、主体和其余参数。"),
    "jug": ("请在3D游标处做一把带柄水壶的展示模型。要有圆润宽腹、上部收口的中空壶身，一侧是弧形把手，"
            "对侧有向外上扬、末端变细的开口壶嘴。三部分可分别调整。不做盖子，不要求水路贯通，保留原物体。",
            "只把壶嘴的末端半径缩小10%，保留其他参数，壶身和把手保持不变。"),
}


@contextmanager
def blender(folder):
    """独立进程不继承凭据。只在无界面、无网络、禁止自动脚本的工厂场景运行。"""
    exe = shutil.which("blender")
    if not exe:
        raise RuntimeError("需要 Blender 5.x")
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "PATH", "WINDIR", "USERPROFILE", "PROGRAMDATA", "APPDATA", "LOCALAPPDATA"}}
    env.update(TEMP=str(ROOT/"build"), TMP=str(ROOT/"build"))
    with (folder/"blender.log").open("wb") as log, subprocess.Popen(
            [exe, "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
             "--python-exit-code", "1", "--python", str(FIXTURE), "--", str(folder)],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW) as child:

        def exchange(request=None):
            """只转交一次测试消息，独立检查原有物体和活动对象。"""
            if request is not None:
                child.stdin.write((json.dumps(request)+"\n").encode("ascii"))
                child.stdin.flush()
            for line in child.stdout:
                if line.startswith(b"NT "):
                    packet = json.loads(line[3:])
                    if not packet.get("originals", True):
                        raise AssertionError("原物体或选区改变")
                    return packet
                log.write(line)
            raise RuntimeError("后台测试场景已退出，详见本轮日志。")

        try:
            version = exchange()["version"]
            yield exchange, version
        finally:
            if child.poll() is None:
                child.stdin.write(b'"exit"\n')
                child.stdin.flush()
                child.communicate(timeout=20)


def capture(packet):
    """无窗口进程只使用测试范围标识。协议解析和后续绑定均用正式实现。"""
    cap = handler._decode(packet["frame"])
    now = monotonic()
    snap = Snapshot(9, "Blender", 7, (0, 0, 800, 600), (), None, now, activity=Activity(True),
                    capabilities=(cap,))
    return Frame(cap.revision, now, True, None, snap.text, snap, snap.rect, snap.title, True, Collaboration().encode(snap))


def execute(exchange, words, record, folder, design):
    """按正式会话发起规划。离屏夹具代替 Win32 窗口传输，执行插件原生写入。"""
    stop, events = Event(), []
    first = capture(exchange("observe"))
    start = perf_counter()
    turns.live(MODEL, first, (), words, [], [], "act", stop, lambda *p: events.append(p))
    record["planning_s"] = round(perf_counter()-start, 3)
    kind, task = events[-1]
    if kind != "proposal" or not isinstance(task, Worklist):
        raise AssertionError(f"未被接纳为目标清单。{kind} {str(task)[:240]}")
    record["goals"] = [dict(id=s.goal.label, requires=list(s.requires)) for s in task.steps]
    record["actions"] = []
    current = capture(exchange("observe"))
    session = SimpleNamespace(worklist=task, closed=stop, owns=lambda snap: snap.hwnd == 9 and snap.pid == 7,
                              feed=SimpleNamespace(latest=lambda max_age: current))
    while action := task.choose(current):
        task.validate(session, action)
        _, bound = resolve("actions").bind(ActionRequest(action, True), current.snapshot)
        spec = features.unpack(bound.plan.action)
        packet = exchange(dict(part=spec))
        after = capture(packet)
        if not features.confirmed(current.snapshot.capabilities[0], after.snapshot.capabilities[0], spec):
            raise AssertionError("回读不一致")
        record["actions"].append(dict(since_start_s=round(perf_counter()-start, 3), part=spec))
        task.submitted(verified=True)
        current = after
    record["status"] = task.status()
    if not task.complete:
        raise AssertionError(task.status())
    evidence = exchange("measure")
    record.update(geometry=evidence["geometry"], images=evidence["images"], originals=evidence["originals"])
    images = [base64.b64encode((folder/name).read_bytes()).decode("ascii") for name in evidence["images"]]
    review_start = perf_counter()
    record["visual"] = turns.review_appearance(MODEL, design, images, stop)
    record["review_s"] = round(perf_counter()-review_start, 3)


def evaluate(case, records):
    """验收规则仅在模型和执行流程全部结束后读取。"""
    result = {}
    first = records[0]
    count = {"cup": 2, "vase": 1, "jug": 3, "twin": 3}[case]
    result["parts"] = all(len(r["geometry"]) == count for r in records)
    result["protection"] = all(r["originals"] for r in records)
    result["visual"] = all(r["visual"]["verdict"] == "consistent" for r in records)
    result["closed"] = all(p["manifold"] and p["volume"] > 0 for r in records for p in r["geometry"])
    result["dependency"] = (len(first["goals"]) == count and
                            all(0 in goal["requires"] for goal in first["goals"][1:]))
    body = first["geometry"][0]
    result["cavity"] = 0 < body["base"] < body["height"]*.3 and body["depth"] > body["height"]*.7
    if case == "vase":
        result["neck"] = body["sections"][3][1] < .8*body["sections"][1][1] and body["rim"] > body["sections"][3][1]
    if case == "cup":
        result["flare"] = body["rim"] > body["sections"][3][1]
    kinds = [a["part"]["kind"] for a in first["actions"]]
    if count > 1:
        i = kinds.index("arc")
        result["attachment"] = all(p["penetration_margin"] > 0 and p["contact_faces"] > 0
                                   for r in records for p in r["geometry"][1:])
        result["clearance"] = all(r["geometry"][i].get("middle_gap", -1) > .03*body["height"] for r in records)
        if case == "jug":
            i = kinds.index("branch")
        if case == "twin":
            sides = {a["part"]["angle"] % 360: j for j, a in enumerate(first["actions"]) if a["part"]["kind"] == "arc"}
            result["sides"] = set(sides) == {0, 180}
            i = sides.get(0, i)
            result["clearance"] = all(p.get("middle_gap", -1) > .03*body["height"]
                                      for r in records for p in r["geometry"][1:])
        second = records[1]
        result["local"] = len(second["actions"]) == 1 and all(
            a["uid"] == b["uid"] and a["mesh"] == b["mesh"] and (a["digest"] != b["digest"]) == (j == i)
            for j, (a, b) in enumerate(zip(first["geometry"], second["geometry"])))
        key, factor = ("reach", 1.2) if case != "jug" else ("tip", .9)
        original = first["actions"][i]["part"]
        patch = second["actions"][0]["part"]
        result["delta"] = (patch["id"] == original["id"] and set(patch["fields"]) == {key}
                           and abs(patch["fields"][key]-factor*original[key]) < 1e-6)
        before, after = first["geometry"][i], second["geometry"][i]
        if case != "jug":
            result["measured_delta"] = abs(after["extent"]-before["extent"]-.2*original["reach"]) < 1e-5
        else:
            result["measured_delta"] = (bool(before["outlet"]) and bool(after["outlet"]) and
                                        abs(after["outlet"]["outer"]/before["outlet"]["outer"]-.9) < 1e-4)
    return result


def desktop(case, report):
    """实际单窗、观察线程、专业操作调度、主线程操作符及共享内存回执。只传出插件摘要。"""
    import win32api
    from dataclasses import replace
    from time import sleep
    from nowtime.application.actions import dispatch, daily
    from nowtime.application.actions.execution import ActionFence
    from nowtime.application.session import Options, Session
    from tests.apps.flows.live_blender_tasks import fixture

    stamp = win32api.GetLastInputInfo()
    if (win32api.GetTickCount()-stamp) & 0xffffffff < 3000:
        raise RuntimeError("桌面正在使用，未启动测试")

    def idle():
        """任何新输入终止测试，不重发动作。"""
        if win32api.GetLastInputInfo() != stamp:
            raise RuntimeError("检测到桌面输入，已停止测试")

    with fixture("FEATURES") as room:
        report["blender"] = room.version
        options = Options(room.source(), operate=True, autonomous=True, progressive=True, provider=MODEL)
        session = Session(options, lambda *_: None)
        stop, fence = Event(), ActionFence()
        try:
            session.start()
            for words in CASES[case]:
                idle()
                record = dict(words=words, actions=[])
                report["records"].append(record)
                session.begin(words)
                frame, _ = session.frame_for_turn(stop, monotonic(), fence)
                if not resolve("actions").objects.planner(frame.snapshot):
                    raise AssertionError("未取得有效的部件写授权")
                # 只发送测试物体参数。即使 Blender 展示工作区标题或文件列表，也不进入模型。
                frame = replace(frame, text="Blender", image=None)
                events = []
                post = lambda *pair: events.append(pair)
                start = perf_counter()
                if daily.first_step(session, MODEL, frame, words, stop, post, fence):
                    raise AssertionError("意外进入单步探索")
                turns.live(MODEL, frame, (), words, session.dialogue, [], "act", stop, post)
                record["planning_s"] = round(perf_counter()-start, 3)
                kind, task = events[-1]
                if kind != "proposal" or not isinstance(task, Worklist):
                    raise AssertionError("未取得组合目标")
                session.worklist = task
                record["goals"] = [dict(id=s.goal.label, requires=list(s.requires)) for s in task.steps]
                deadline = monotonic()+12
                while not task.complete:
                    idle()
                    if monotonic() > deadline:
                        raise TimeoutError(task.status())
                    fresh, _ = session.frame_for_turn(stop, fence.finished_at, fence)
                    action = task.choose(fresh)
                    if not action:
                        sleep(.025)
                        continue
                    owner = SimpleNamespace(session=session, pending=action, action_fence=fence,
                                            deep=None, stop=stop, near=False, working=False, listening=False,
                                            refresh=lambda: None, panel=SimpleNamespace(close_plan=lambda: None),
                                            work=lambda fn, **_: fn(stop, post))
                    sleep(dispatch.pause_before_step(owner)/1000)
                    idle()
                    dispatch.execute(owner, True)
                    if events[-1][0] != "action_result" or events[-1][1][0].action_id != action.action_id:
                        raise AssertionError("没有收到同一动作回执")
                    result = events[-1][1][1]
                    if result.error or result.effect != "已满足":
                        raise AssertionError(result.error or result.effect)
                    record["actions"].append(dict(since_start_s=round(perf_counter()-start, 3),
                                                  part=features.unpack(action.action), effect=result.effect))
                    task.submitted(verified=True)
                    task.after = fence.finished_at
                    session.feed.refresh()
                record["status"] = task.status()
                record["actual"] = room.verify()
                if room.extra_writes or record["actual"]["新增数"] != {"cup": 2, "vase": 1, "jug": 3, "twin": 3}[case]:
                    raise AssertionError(record["actual"])
                print(task.status(), record["actual"], flush=True)
                session.worklist = None
                session.complete(task.status(), [])
            idle()
        finally:
            stop.set()
            session.close()


def main():
    """每次独立存证，禁止覆盖之前的结果。"""
    args = argparse.ArgumentParser()
    args.add_argument("--real-model", action="store_true", required=True)
    args.add_argument("--case", choices=CASES, required=True)
    args.add_argument("--desktop", action="store_true")
    options = args.parse_args()
    from datetime import datetime
    folder = ROOT / "本地发布测试/测试任务/2026-12-30-多目标建模" / (datetime.now().strftime("%H%M%S-")+options.case+("-win32" if options.desktop else ""))
    folder.mkdir(parents=True, exist_ok=False)
    report = dict(model=MODEL.model, case=options.case, records=[])
    try:
        if options.desktop:
            desktop(options.case, report)
            return
        with blender(folder) as (exchange, version):
            report["blender"] = version
            for words in CASES[options.case]:
                record = dict(words=words)
                report["records"].append(record)
                execute(exchange, words, record, folder, CASES[options.case][0])
                print(record["status"], record["visual"], flush=True)
            report["checks"] = evaluate(options.case, report["records"])
            report["checks"]["tamper"] = handler._decode(exchange("tamper")["frame"]).paused
            if not all(report["checks"].values()):
                raise AssertionError(report["checks"])
    except Exception as exc:
        report["error"] = str(exc)[:400]
        raise
    finally:
        (folder/"结果.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
        print(folder, flush=True)


if __name__ == "__main__":
    main()
