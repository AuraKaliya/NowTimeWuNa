"""自绘画布与专业操作判据。只读取用例定义和独立观测，不需要桌面或运行中的目标。"""

from collections import Counter

from tests.actions import benchmark
from tests.apps.fixtures import blender_checks as blender


RED, BLUE, GREEN = "红色圆形", "蓝色正方形", "绿色三角形"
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
