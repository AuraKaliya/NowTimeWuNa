"""L3 的显式资源和证据。仅由总控在已获授权的独立子进程执行，预览和复核不打开桌面。"""

from collections import Counter
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
import re
import shutil
from unittest.mock import patch
from uuid import uuid4

from .catalog import ROOT, cases, plan


# 单独限定允许带外部权限运行的目标，清单改动不得把权限转给其他方法或脚本。
_CASES = {
    "WATCH-001": ("Desktop", ("desktop",),
                  "tests.desktop.test_family_watch.FamilyWatch.test_watch_follows_process_and_modal_then_returns"),
    "BLENDER-001": ("RealApps", ("apps",), "tests.apps.flows.blender_flow"),
    "FILE-001": ("RealApps", ("desktop", "apps"), "tests.apps.flows.virtual_mouse_flow"),
    "VISION-001": ("Device", ("device",), "tests.vision.test_gpu_ocr_device.GPUDeviceTest.test_real_cuda_worker"),
    "LIVE-001": ("Online", ("online",), "tests.providers.test_providers.LiveProviderTest.test_greeting"),
}


class Unavailable(RuntimeError):
    """仅在任务启动前缺少已知依赖时，可让其他独立任务继续执行。"""


def resources(key):
    """从已登记的执行方式声明运行条件。COOP-05 的接管发生在实际 Blender 中。"""
    if key in _CASES:
        return list(_CASES[key][1])
    if key not in {t["id"] for t in cases()["TASK-001"]["tasks"]}:
        raise ValueError("没有登记对应的 L3 任务")
    if key.startswith(("WEB-", "FILE-", "BLEND-")) or key == "COOP-05":
        return ["desktop", "apps"]
    if key.startswith(("WIN-", "COOP-")) or key == "TASK-01":
        return ["desktop"]
    raise ValueError("未确认任务所需的资源")


def _definition(spec):
    """稳定序列化用例声明，不受对象键顺序影响。"""
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _binding(kind, ids, typing, token):
    """只接受固定入口和库顺序，不允许用实际跑完的子集事后反推计划。"""
    if (type(ids) is not list or not ids or any(type(i) is not str for i in ids)
            or type(typing) is not bool or type(token) is not str or not re.fullmatch("[0-9a-f]{64}", token)):
        raise ValueError("批次标识、范围或输入条件无效")
    library = cases()
    if kind == "case" and not typing and len(ids) == 1 and ids[0] in _CASES:
        spec = library[ids[0]]
        scope, _, target = _CASES[ids[0]]
        if spec["scope"] != scope or spec["targets"] != [target]:
            raise ValueError("外部目标与许可范围不符")
    elif kind == "local":
        spec = library["TASK-001"]
        if ids != [t["id"] for t in spec["tasks"] if t["id"] in ids]:
            raise ValueError("本机任务顺序、编号或数量错误")
    else:
        raise ValueError("不支持该批次")
    return dict(kind=kind, ids=ids, typing=typing, token=token, definition=_definition(spec))


@contextmanager
def _desktop():
    """占用产品实例锁，检查桌面空闲。只在显式的专窗批次加载 Windows 依赖。"""
    from PySide6.QtCore import QLockFile
    from nowtime.paths import PATHS
    from tests.desktop.fixtures.task_host import Idle

    idle = Idle()
    lock = QLockFile(str(PATHS.cache / "tmp" / "nowtime.lock"))
    if not lock.tryLock(100):
        raise RuntimeError("存在运行中的用户实例或无法获取实例锁")
    # FILE-001 另启子进程，仍须以最初的输入时刻为准，不能在用户停手后重新取得许可。
    previous = os.environ.get("NOWTIME_TEST_IDLE_STAMP")
    try:
        idle.check()
        os.environ["NOWTIME_TEST_IDLE_STAMP"] = str(idle.last)
        yield idle
    finally:
        if previous is None:
            os.environ.pop("NOWTIME_TEST_IDLE_STAMP", None)
        else:
            os.environ["NOWTIME_TEST_IDLE_STAMP"] = previous
        lock.unlock()


@contextmanager
def _greeting(data):
    """在 HTTP 传输前限制固定问候的目的地、正文和次数。证据不含请求头或回复原文。"""
    import httpx

    send = httpx.AsyncHTTPTransport.handle_async_request
    payload = {"messages": [{"role": "user", "content": "仅回复以下短语，不要引号。你好，NowTime。"}],
               "stream": True, "model": "deepseek-flash", "thinking": {"type": "disabled"}}

    async def once(transport, request):
        """只有首个符合固定协议的请求允许到达真实传输。"""
        if (data["requests"] or request.method != "POST" or
                str(request.url) != "https://api.deepseek.com/chat/completions" or
                json.loads(request.content) != payload):
            raise ValueError("超出单次问候的请求范围")
        data["requests"] += 1
        return await send(transport, request)

    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", once):
        yield


def _case(binding, idle):
    """入口复用运行器的隔离、发现和退出检查。只保存稳定目标与状态。"""
    from .execute import run

    key, = binding["ids"]
    request = plan(None, _CASES[key][0], key)
    if request["targets"] != [_CASES[key][2]] or _definition(request["case"]) != binding["definition"]:
        raise ValueError("外部专项在准备期间发生变化")
    if request["blocked"] and key == "VISION-001":
        raise Unavailable("缺少设备测试组件")
    if request["blocked"]:
        raise RuntimeError("专项运行条件不满足")
    if key == "BLENDER-001" and not shutil.which("blender"):
        raise Unavailable("需要 Blender 5.x")
    if key == "LIVE-001" and not os.environ.get("DEEPSEEK_API_KEY", "").strip():
        raise Unavailable("缺少问候测试所需的凭据")
    binding["run"] = uuid4().hex
    path = ROOT / "build" / "external-runs" / binding["run"]
    path.mkdir(parents=True)
    data = {"绑定": binding, "requests": 0, "已退出": False, "exit": 2, "checks": []}
    with (path / "实测.json").open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False)
    try:
        with (_greeting(data) if key == "LIVE-001" else nullcontext()):
            if idle:
                idle.check()
            code, rows = run(request)
        data.update(exit=code, checks=[row[:2] for row in rows], 已退出=True)
        if idle:
            idle.check()
    except (Exception, KeyboardInterrupt):
        # 中止不是缺依赖。即使已经发出请求但未取得测试结果，也保留已用预算，不保存异常原文。
        data.update(exit=2, 中止=True)
    (path / "实测.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    return path


def _local(binding, idle):
    """保留本机任务原有专窗采样、退出核实和禁用 HTTP 的行为。"""
    from .execute import isolate
    isolate("Desktop")
    from tests.desktop.flows import live_tasks

    ids = binding["ids"]
    tasks = live_tasks.plan(ids)
    if _definition(live_tasks.benchmark.library()) != binding["definition"]:
        raise ValueError("本机任务在准备期间发生变化")
    software = live_tasks.versions()
    for group, name in ((live_tasks.evidence.BLENDER, "Blender"), (live_tasks.evidence.WEB, "Chrome"),
                        (live_tasks.evidence.FILES, "Explorer")):
        if set(ids).intersection(group) and software[name] == "未找到":
            raise Unavailable(f"缺少 {name}")
    if set(ids).intersection(live_tasks.evidence.WPF):
        live_tasks.compile_host()
    idle.check()
    live_tasks.run(tasks, binding["typing"], software, binding=binding)
    return ROOT / "build" / "task-runs" / binding["run"]


def run_batch(kind, ids, typing, token):
    """总控已确认权限、互斥和预算。新建单独证据，返回严格限定的编号与摘要。"""
    if not __debug__:
        raise RuntimeError("测试不能使用优化模式")
    binding = _binding(kind, ids, typing, token)
    needs = {r for key in ids for r in resources(key)}
    tmp = ROOT / "build" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(tmp)
    if "desktop" in needs:
        os.environ.pop("QT_QPA_PLATFORM", None)
    with (_desktop() if "desktop" in needs else nullcontext()) as idle:
        path = (_case if kind == "case" else _local)(binding, idle)
    raw = (path / "实测.json").read_bytes()
    return {"run": path.name, "sha256": hashlib.sha256(raw).hexdigest()}


def _review_case(key, data):
    """核对实际通过的目标身份，包括设备用例独有的算子检查。"""
    expected = (["ocr-kernels"] if key == "VISION-001" else []) + [_CASES[key][2]]
    count = data["requests"]
    if (type(count) is not int or count not in (0, 1) or count and key != "LIVE-001"
            or type(data["exit"]) is not int or data["exit"] not in range(4)):
        raise ValueError("外部用例的调用次数或退出信息无效")
    ok = data["exit"] == 0 and data["已退出"] is True and "中止" not in data
    if ok and (count != int(key == "LIVE-001") or data["checks"] != [[t, "passed"] for t in expected]):
        raise ValueError("实测目标与通过记录不符")
    return dict(ok=ok, passed=[key] if ok else [], requests=count,
                blocked=data["exit"] == 2 or "中止" in data or data["已退出"] is not True)


def _observed(row, typing, result):
    """核对参照输入、回执与实际提交。接管前允许已完成的步骤，禁止接管后追加操作。"""
    counts = ("采样数", "参照字符", "发令至答复间参照字符", "参照失焦事件", "参照失活事件", "提交数")
    if not isinstance(row, dict) or any(type(row.get(k)) is not int or row[k] < 0 for k in counts):
        return False
    key = result["编号"]
    actions = row.get("动作回执")
    if (type(actions) is not list or any(type(a) is not list or len(a) != 2 for a in actions)
            or row["提交数"] != sum(a[0] != "未发出" for a in actions)):
        return False
    if key in ("WIN-06", "WIN-09", "COOP-01", "COOP-03", "COOP-04", "COOP-05") and row.get("受控干预") is not True:
        return False
    if key == "COOP-05" and row.get("原物体写权限暂停") is not True:
        return False
    if result["响应"] in ("完成", "恢复"):
        if (not row["提交数"] or result["途径"] == "未执行"
                or any(a != ["已受理", "已满足"] for a in actions if a[0] != "未发出")
                or result["响应"] == "恢复" and row.get("已取得新帧") is not True):
            return False
    elif row["提交数"] != int(key in ("COOP-01", "COOP-02")):
        return False
    sent, overlap = row["参照字符"], row["发令至答复间参照字符"]
    return (row["采样数"] >= 3 and row["参照失焦事件"] == row["参照失活事件"] == 0
            and row.get("焦点偏离") is False and "工作异常" in row and row["工作异常"] is None
            and "在线请求" not in row and "中止" not in row
            and (sent >= 2 and 0 < overlap <= sent if typing else sent == overlap == 0))


def local_passed(status, result, event, typing):
    """实测和事后复核共享同一业务及输入判据，在下一项启动前执行。"""
    return status == "通过" and _observed(event, typing, result)


def _review_local(ids, typing, data):
    """按冻结的定向范围重算任务结果。完整库的其他行必须保留为未测。"""
    from tests.actions import benchmark

    env = data["环境"]
    observed = data["观察"]
    mode = "参照编辑框持续接收定向 WM_CHAR" if typing else "空闲参照编辑框"
    full = [t["id"] for t in benchmark.library()["tasks"]]
    if (data.get("专项", "TASK-001") != "TASK-001" or [t["编号"] for t in data["实测"]] != full
            or env["输入模式"] != mode or env["模型"] != "本地规划，固定提议，禁止模型联网"
            or list(observed) != ids[:len(observed)]):
        raise ValueError("实测范围或执行方式变化")
    summary = benchmark.score(data)
    score = summary["逐项"]
    if any(status != "未测" and key not in observed for key, status in score.items()):
        raise ValueError("计划外写入或缺少观察记录")
    rows = {r["编号"]: r for r in data["实测"]}
    blocked = data["已退出"] is not True or any("中止" in item for item in observed.values())
    passed, issues = [], {}
    for key, event in observed.items():
        if "中止" in event or score[key] == "未测":
            issues[key] = "中止或缺少终态"
        elif score[key] != "通过":
            issues[key] = "终态、响应或干扰判据未通过"
        elif not local_passed(score[key], rows[key], event, typing):
            issues[key] = "输入监测或提交回执不符"
        elif data["已退出"] is not True:
            issues[key] = "批次退出未确认"
        else:
            passed.append(key)
    unavailable = ids[len(observed):]
    issues.update(dict.fromkeys(unavailable, "尚未启动"))
    counts = Counter(rows[k]["响应"] for k in observed if score[k] != "未测")
    interference = {k: v for k, v in summary["风险次数"].items() if k != "误报完成"}
    stats = dict(构建=env["构建"], 干扰=interference, 干扰次数=sum(interference.values()), 响应=dict(counts))
    return dict(ok=not blocked and passed == ids, passed=passed, blocked=blocked, requests=0,
                unavailable=unavailable, stats=stats, issues=issues)


def review_batch(kind, ids, typing, token, ref):
    """不加载桌面模块。核对文件、批次绑定、输入模式及实际业务结果。"""
    binding = _binding(kind, ids, typing, token)
    if (type(ref) is not dict or type(ref.get("run")) is not str
            or not re.fullmatch("[0-9a-f]{32}", ref["run"])):
        raise ValueError("原始证据编号错误")
    binding["run"] = ref["run"]
    directory = "external-runs" if kind == "case" else "task-runs"
    raw = (ROOT / "build" / directory / ref["run"] / "实测.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref.get("sha256"):
        raise ValueError("实测记录发生变化")
    data = json.loads(raw)
    if data["绑定"] != binding or type(data["绑定"]["typing"]) is not bool:
        raise ValueError("实际范围与原计划不符")
    if kind == "case":
        return _review_case(ids[0], data)
    return _review_local(ids, typing, data)
