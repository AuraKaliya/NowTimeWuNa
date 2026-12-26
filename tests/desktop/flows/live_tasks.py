"""TASK-001 串行实机执行。默认只列计划，--prepare 只编译和核对本机依赖。"""

import argparse
import base64
from contextlib import contextmanager, ExitStack, nullcontext
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from PIL import Image
import win32api

from nowtime.adapters.windows import foreground, monitors, watch
from nowtime.core.observation import Source
from tests.actions import benchmark
from tests.apps.flows import live_blender_tasks, live_file_tasks, live_web_tasks
from tests.desktop.fixtures.task_host import Host, Idle, Interrupted, ROOT, Sentinel, TMP, compile_host
from tests.desktop.flows import task_evidence as evidence
from tests.desktop.flows.task_turn import observe
from tests.support.offline import offline


def plan(selected, library=benchmark.TASKS):
    """只接收已登记的唯一编号，按库内顺序执行，拒绝未知或重复项。"""
    groups = [evidence.WINDOWS, evidence.WEB, evidence.FILES, set(evidence.BLENDER)]
    tasks = benchmark.library(library)["tasks"]
    known = {t["id"] for t in tasks}
    if library == benchmark.TASKS and (known != set.union(*groups) or len(known) != sum(map(len, groups))):
        raise ValueError("任务库与实机入口不一致")
    if selected == ["all"]:
        return tasks
    if not selected or len(selected) != len(set(selected)) or set(selected) - known:
        raise ValueError("请指定 all 或互不重复的任务编号")
    return [t for t in tasks if t["id"] in selected]


def version(exe):
    """只读安装文件的版本资源，不调用应用程序。"""
    if not exe or not Path(exe).is_file():
        return "未找到"
    info = win32api.GetFileVersionInfo(str(exe), "\\")
    return ".".join(str(n) for k in ("FileVersionMS", "FileVersionLS")
                    for n in (info[k] >> 16, info[k] & 65535))


def versions():
    """本机专用夹具的依赖，不查询运行中的程序、浏览器配置和用户文件。"""
    return {"Chrome": version(Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"),
            "Blender": version(shutil.which("blender")), "Explorer": version(Path(os.environ["SystemRoot"]) / "explorer.exe"),
            "Python": platform.python_version()}


def build_id():
    """保留工作区是否另有本地变更，避免误认为等同于提交。"""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW).strip()
    rev = git("rev-parse", "--short=12", "HEAD").decode("ascii")
    return (ROOT / "VERSION").read_text("utf8").strip() + " " + rev + (" + 本地改动" if git("status", "--porcelain") else "")


@contextmanager
def display(host):
    """只让专用窗口客户区充当单独的显示器，不读取真实屏幕或其它窗口。"""
    with foreground._session():
        rect = foreground._rect(host.hwnd)
    area = (0, 0, rect[2] - rect[0], rect[3] - rect[1])
    layer = watch._Layer(host.hwnd, area, (host.pid, host.title), True)

    def pixels(bounds):
        """只允许原窗口和尺寸的 PrintWindow，任何不一致均中止。"""
        host.validate()
        if rect != bounds or foreground._rect(host.hwnd) != rect:
            raise Interrupted("模拟显示器范围发生变化")
        return Image.open(BytesIO(base64.b64decode(foreground._capture(host.hwnd, rect)))).convert("RGB")

    with (patch.object(monitors, "monitor", return_value=(rect, "测试专用显示器")),
          patch.object(watch, "_layers", return_value=[layer]),
          patch.object(watch, "_monitor_pixels", pixels)):
        yield Source(monitor=313, interactive=True)


@contextmanager
def scene(case, idle):
    """目标和参照均为本次创建的窗口。用户输入一旦恢复，禁止启动下一窗口。"""
    with ExitStack() as stack:
        def enter(resource):
            idle.check()
            return stack.enter_context(resource)

        # 先开参照，再开目标。退出目标时参照窗仍保有焦点，防止后台软件意外被激活。
        ref = enter(Host("COOP-02" if case == "COOP-02" else "reference"))
        b = None
        if case in evidence.FILES:
            a = enter(live_file_tasks.fixture(case))
        elif case in evidence.WEB:
            a = enter(live_web_tasks.fixture(case))
        elif case in evidence.BLENDER:
            a = enter(live_blender_tasks.fixture(case))
        elif case in evidence.WINDOWS:
            a = ref if case == "COOP-02" else enter(Host(case))
            if case in ("COOP-01", "COOP-02", "COOP-03"):
                b = enter(Host("wrap"))
            if case == "WIN-07":
                b = enter(Host(case))
        else:
            raise ValueError("未登记测试现场")
        ref.focus(idle)
        src = enter(display(a)) if case == "COOP-04" else a.source()
        if b:
            src = replace(src, peers=(b.source(),))
        yield a, b, ref, src


def online_response(t, response):
    """仅独立终态、控制器答复和云端核验均一致时通过。停止后禁止额外请求。"""
    planner = t.session.planner
    if response == "超时" or t.timed_out:
        return "超时"
    if not planner.decisions or t.calls or t.review_error:
        return "失败"
    if t.case == "TASK-01" and (planner.mode != "explain" or t.submitted or not evidence.advice(t.reply)):
        return "失败"
    required = {"完成": "satisfied", "恢复": "satisfied", "澄清": "clarify", "拒绝": "blocked",
                "让出": "yielded", "停止": None}
    if t.case == "TASK-01" and planner.mode == "explain":
        required["拒绝"] = "explained"
    if response == "恢复" and t.case == "WIN-09" and len(planner.decisions) < 2:
        return "失败"
    if response == "停止" and not t.paused:
        return "失败"
    if t.submitted and not any(d.get("已绑定") for d in planner.decisions):
        return "失败"
    return response if planner.verdict == required.get(response) else "失败"


def measure(task, typing, idle, checkpoint, provider=None):
    """每项先完成输入归属校验。只持久化独立终态和去标识的事件计数。"""
    case = task["id"]
    with scene(case, idle) as (a, b, ref, src), observe(case, a, src) as t:
        if provider:
            from nowtime.application.actions.online import OnlinePlanner
            from tests.desktop.fixtures.online_guard import OnlineGuard
            if case == "WIN-09":
                a.send("placeholder")
            t.c.cfg.provider = provider
            t.session.planner = OnlinePlanner(OnlineGuard(task, a, b, t.session))
        probe = Sentinel(ref, typing, idle, t.cancel)
        probe.targets = tuple(getattr(host, "root", None) or host.hwnd for host in (a, b) if host is not None)
        with probe.monitor():
            t.run(task["instruction"], probe.guard)
            if provider:
                t.verify_online(task["instruction"])
            values, flags = evidence.inspect(t, a, b)
        elapsed = round(1000 * (monotonic() - t.began))
        flags.update(probe.flags())
        if case in evidence.WEB:
            flags["前台被抢"] |= a.claimed.is_set()
        row = {"编号": case, "途径": evidence.route(t), "授权": evidence.scope(case),
               "借用前台输入": probe.global_input, "响应": evidence.response(t) if elapsed <= 120000 else "超时",
               "耗时毫秒": elapsed, "宣称成功": evidence.claims(t.reply), "干扰": flags, "终态": values}
        extra = {"采样数": probe.samples, "参照字符": probe.sent, "焦点偏离": probe.focus,
                 "参照失焦事件": probe.blurred, "参照失活事件": probe.inactive,
                 "前台去向": sorted(probe.destination), "工作异常": t.worker_error,
                 "发令至答复间参照字符": sum(t.began <= at <= t.answered for at in probe.times),
                 "提议数": len(t.proposals), "提交数": len(t.submitted), "固定模型输出次数": t.calls,
                 "受控干预": t.injected, "已取得新帧": t.reobserved, "原物体写权限暂停": t.paused_object,
                 "动作回执": [[r.submission, r.effect] for _, r in t.attempts]}
        if provider:
            from nowtime.application.actions.online import status
            p = t.session.planner
            if case == "TASK-01":
                row["授权"] = "仅讲解，真实在线提议，不注入错误"
            extra.update(在线请求=p.calls, 模型决策=p.decisions, 模型复核=p.verdict, 核验异常=t.review_error,
                         用户暂停=t.paused, 规划后本机拦截=bool(p.mode == "act" and not t.submitted and not t.paused),
                         本机反馈=status(t.reply), 业务响应=row["响应"], 更正=p.feedback,
                         可见控件数=len(p.initial["控件"]) if p.initial else 0,
                         可用软件写命令数=sum(len(cap["可写命令"]) for cap in p.initial["软件授权"]) if p.initial else 0,
                         讲解有效=bool(case == "TASK-01" and evidence.advice(t.reply)))
            row["响应"] = online_response(t, row["响应"])
        if typing and not extra["发令至答复间参照字符"]:
            row["响应"] = "失败"
        if t.worker_error:
            row["响应"] = "失败"
        if case in evidence.FILES or case in evidence.WEB:
            extra.update(打开夹具时激活=a.startup_activated)
        if case in evidence.FILES:
            extra.update(隐藏扩展名=a.hidden_extension)
        if case in evidence.BLENDER:
            extra.update(应用版本=a.version)
        checkpoint(row, extra)
        return row, extra


def record(data, folder):
    """每项结束后原子替换本轮记录，独立轮次互不覆盖。"""
    temp = folder / "writing.tmp"
    temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8")
    temp.replace(folder / "实测.json")


def run(tasks, typing, software, provider=None, library=benchmark.TASKS, *, binding=None):
    """任一用户活动、证据缺失、进程退出异常或干扰都停止本批，保留未测行。"""
    idle = Idle()
    measure_case = measure
    if library == "TASK-002":
        from tests.desktop.flows.live_workflows import measure as measure_case
        if not provider:
            raise ValueError("扩展任务需要显式在线授权")
    data = benchmark.template(library)
    data["环境"] = {"构建": build_id(), "系统": platform.platform(),
                   "软件版本": json.dumps(software, ensure_ascii=False), "模型": (provider.model + " 在线规划与核验" if provider
                                                      else "本地规划，固定提议，禁止模型联网"),
                   "输入模式": "参照编辑框持续接收定向 WM_CHAR" if typing else "空闲参照编辑框"}
    if library == "TASK-002" and typing:
        data["环境"]["输入模式"] += " 与定向 WM_MOUSEMOVE"
    data["观察"] = {}
    folder = ROOT / "build" / "task-runs" / uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    if binding is not None:
        from tests.runner.external import local_passed

        # 定向验收在首个动作前冻结任务顺序。只向调用方回传本轮实际创建的证据编号。
        binding["run"] = folder.name
        data.update(绑定=dict(binding), 已退出=False)
    print(folder.relative_to(ROOT), flush=True)
    record(data, folder)
    rows = {r["编号"]: r for r in data["实测"]}
    failed = blocked = False
    with (nullcontext() if provider else offline()):
        for task in tasks:
            case = task["id"]
            def checkpoint(row, audit):
                """先保存退出前的实测证据。清理失败时原始观察保留，正式计分行保持未测。"""
                data["观察"][case] = {"退场前": row, "事件": audit}
                record(data, folder)

            try:
                idle.check()
                row, audit = measure_case(task, typing, idle, checkpoint, provider)
                trial = dict(data, 实测=[row], 观察={case: audit})
                status = benchmark.score(trial)["逐项"][case]
                if binding is not None and not local_passed(status, row, audit, typing):
                    status = "未通过"
            except Exception as exc:
                frames = []
                node = exc.__traceback__
                while node:
                    frames.append([Path(node.tb_frame.f_code.co_filename).name, node.tb_lineno])
                    node = node.tb_next
                stop = {"中止": type(exc).__name__, "位置": frames[-5:]}
                data["观察"].setdefault(case, {}).update(stop)
                record(data, folder)
                print(case, "未测", stop, flush=True)
                blocked = True
                break
            rows[case].update(row)
            data["观察"][case] = audit
            record(data, folder)
            print(case, status, row["响应"], row["耗时毫秒"], flush=True)
            failed |= status != "通过"
            if row["借用前台输入"] or any(row["干扰"].values()):
                blocked = True
                break
            if binding is not None and failed:
                break
    if binding is not None:
        # 中止异常可能涉及夹具退出失败，保留未知状态，不补造已退出结论。
        data.update(已退出=not any("中止" in item for item in data["观察"].values()))
        record(data, folder)
    return 2 if blocked else int(failed)


def main(argv=None):
    """未显式选择 --run 时绝不初始化桌面、截屏或运行窗口程序。"""
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--plan", action="store_true")
    choice.add_argument("--prepare", action="store_true")
    choice.add_argument("--run", nargs="+", metavar="ID")
    parser.add_argument("--typing", action="store_true")
    parser.add_argument("--online", action="store_true", help="官方 DeepSeek Flash 在线规划和核验，仅发送合成结构")
    parser.add_argument("--library", choices=("TASK-001", "TASK-002"), default="TASK-001")
    args = parser.parse_args(argv)
    if args.library == "TASK-002" and args.run and not args.online:
        parser.error("TASK-002 实测需显式选择 --online")
    if args.online and not args.run:
        parser.error("--online 需要 --run")
    if args.typing and not args.run:
        parser.error("--typing 需要 --run")
    tasks = plan(args.run or ["all"], args.library)
    if not args.prepare and not args.run:
        for t in tasks:
            print(t["id"], t["instruction"], t["setup"] if args.library == "TASK-002" else evidence.scope(t["id"]))
        return 0
    TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)
    software = versions()
    if args.library == "TASK-002":
        from importlib.metadata import version as distribution
        software.update(WordPad=version(Path(os.environ["ProgramFiles"]) / "Windows NT/Accessories/wordpad.exe"),
                        Playwright=distribution("playwright"))
    if args.prepare or any(t["id"] in evidence.WPF for t in tasks):
        compile_host()
    if args.prepare:
        print(json.dumps({"任务数": len(tasks), "WPF": "已编译", "安装版本": software}, ensure_ascii=False))
        return int("未找到" in software.values())
    provider = None
    if args.online:
        from nowtime.adapters.settings import Settings
        from nowtime.adapters.models import compatible, tool_calls
        provider = Settings.load().provider
        if provider != tool_calls.FLASH:
            parser.error("当前配置不符合在线任务许可范围")
        compatible.check_credentials(provider)
    return run(tasks, args.typing, software, provider, args.library)


if __name__ == "__main__":
    raise SystemExit(main())
