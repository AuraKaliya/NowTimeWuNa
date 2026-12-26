"""日常面板 Blender 任务与几何判据。离线复核无需载入 Win32 或 Blender 驱动。"""

from math import isclose

from tests.actions import benchmark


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
