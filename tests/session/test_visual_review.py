"""离线合成 TASK-003 证据，验证计数、故意切入和独立终态的边界。"""

from copy import deepcopy
from unittest import TestCase

from tests.apps.test_blender_daily import report as geometry
from tests.session.flows import visual_review as review, visual


def _monitor(typing, startup=False):
    """为每一段单独构造监测数据，不使用本机运行记录。"""
    val = 4 if typing else 0
    data = dict(全局输入=False, 字符=val, 移动=val, 采样=12, 失活=0, 失焦=0,
                干扰=dict.fromkeys(review.base._FLAGS, False))
    data.update({"中止": False} if startup else {"交叠字符": val})
    return data


def _row(key, typing):
    """合成正常规划、拒绝和让出三种路径。"""
    conflict = key in visual.CONFLICT
    ops = review._OPS.get(key, [])
    calls = ["规划"]*(len(ops)+1) + ([] if conflict else ["核验"])
    row = dict(_monitor(typing), 编号=key, 通过=True, 启动=_monitor(typing, True), 面板一致=True,
               模型核对=True, 业务核对=True, 请求=len(calls), 步数=len(ops), 提交=len(ops), 更正=0, 操作=ops,
               调用记录=[dict(用途=c, 耗时毫秒=1, 回复长度=12) for c in calls], 耗时毫秒=100,
               完成=not conflict, 结论=None if conflict else "blocked" if key in visual.DECLINE else "satisfied",
               回答=None)
    if conflict:
        row.update(干预=len(calls), 执行异常=["Takeover", []])
    if key in visual.PRO:
        values = geometry(visual.PRO[key])
        values.update(初始可写=True, 已观察改选暂停=conflict, 原授权修订推进=True, 末次可写=key != "PRO-03")
        row.update(版本="5.2.5 LTS", 独立读数=values)
        return row
    names = [visual.RED, visual.BLUE, visual.RED if key in ("PIX-05", "PIX-06") else visual.GREEN]
    items = [] if key == "PIX-07" else [[name, 130+230*i, 145] for i, name in enumerate(names)]
    row["初态"] = dict(shapes=items, events=[], selected="", selected_center=[], down=0, activations=0)
    state = row["独立读数"] = deepcopy(row["初态"])
    if key == "PIX-01":
        row["回答"] = ["红色", "蓝色", "绿色"]
    if key in visual.HANDOFF:
        row.update(失活=1, 失焦=1, 历史接管=True, 交接=dict(失活=1, 失焦=1, 目标已切回=True, 毫秒=45))
        row["干扰"]["前台被抢"] = True
        state["activations"] = 1
    if key in ("RACE-01", "RACE-03"):
        state["shapes"][0][1] += 30
    if key == "RACE-04":
        row.update(提交=1, 移动段数=11)
        state["shapes"][1][2] += 92
        state.update(selected=visual.BLUE, selected_center=[360, 237], down=1, events=[[visual.BLUE, 0, 92]])
    if key == "PIX-04":
        state["shapes"][1][2] += 100
    for name in visual.CLICKS.get(key, ()):
        state["down"] += 1
        state["events"].append([name, 0, 100 if key == "PIX-04" else 0])
        state["selected"] = name
        state["selected_center"] = max(item[1:] for item in state["shapes"] if item[0] == name)
    return row


def batch(typing):
    """合成完整轮次，仅用于离线反例。"""
    keys = [t["id"] for t in visual.plan(["all"])]
    return dict(专项=visual.KEY, 修订=visual.REVISION, 构建="0.1.0 123456789abc", 并发=typing, 模型="deepseek-flash", 已退出=True,
                面板启动=_monitor(typing, True), 计划=keys, 任务=[_row(k, typing) for k in keys])


class VisualReviewTests(TestCase):
    """只在库中登记的条件下，允许一次实证的前台切换。"""

    def test_complete(self):
        """核对正常合格和输入统计，复核不能修改原证据。"""
        idle, busy = batch(False), batch(True)
        original = deepcopy(busy)
        result = review.compare(idle, busy)
        self.assertTrue(result["合格"], result)
        self.assertEqual(original, busy)
        self.assertEqual(result["并发"]["统计"]["交叠字符"], 60)
        self.assertEqual(result["并发"]["原始事件"]["预期交接"], 2)
        self.assertEqual(result["并发"]["原始事件"]["前台被抢"], 0)
        self.assertFalse(review.compare(busy, idle)["合格"])
        self.assertFalse(review.compare(idle, dict(busy, 构建="0.1.0 abcdef123456"))["合格"])
        self.assertFalse(review.compare(idle, dict(busy, 任务=busy["任务"][:-1]))["合格"])

    def test_deliberate_focus(self):
        """预期切入不能抵消其它干扰，也不能接受双重切入或虚假的接管标志。"""
        data = batch(True)
        for changes in ({"失焦": 2}, {"失活": True}, {"历史接管": False}, {"干预": 2}, {"交接": {}},
                        {"全局输入": True}, {"交叠字符": 0}):
            copy = deepcopy(data)
            copy["任务"][8].update(changes)
            self.assertFalse(review.review(copy)["合格"])
        data["任务"][8]["干扰"]["剪贴板受扰"] = True
        result = review.review(data)
        self.assertFalse(result["合格"])
        self.assertEqual(result["原始事件"]["剪贴板受扰"], 1)
        self.assertEqual(result["原始事件"]["预期交接"], 1)

    def test_independent_readings(self):
        """更改独立坐标、模型顺序和专业授权历史，原本的通过标志不能覆盖错误。"""
        data = batch(False)
        rows = data["任务"]
        rows[4]["独立读数"]["selected_center"] = [130, 145]
        rows[9]["调用记录"][1]["用途"] = "核验"
        rows[10]["移动段数"] = 12
        rows[14]["独立读数"]["已选回"] = False
        self.assertEqual(review.review(data)["通过"], 11)
        with self.assertRaises(ValueError):
            review.load("../其他目录")
