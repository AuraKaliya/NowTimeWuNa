"""用同一宿主独立生成的参考轨迹和空白操作，核验多笔改动、撤回和停止边界。"""

from collections import Counter
from copy import deepcopy
import json
import sys


def require(ok, reason):
    """不依赖解释器断言选项。"""
    if not ok:
        raise ValueError(reason)


def confirm(record, case):
    """从真实源格与原端收件重建每笔预期变化，插件回报独立对照。"""
    name = case["name"]
    host, series = case["host"], case["plugin"]
    plain = record["baselines"][case["change"]]
    paths = [*record["reference"]["paths"], record["reference"]["backup"]]

    def check(ok, detail):
        """保留现场和拒绝原因，便于区分手势不一致与工作台被改写。"""
        require(ok, (record["scene"], record["scale"], name, detail))

    check(host and series, "缺少独立报告，结果不明")
    segments = series["segments"]
    if any(s["status"] in ("uncertain", "exiting") for s in segments) or (
            series["status"] == "stopped" and len(segments) == series["started"]
            and all(s["status"] in ("observed", "reversed", "cancelled") for s in segments)):
        progress = [(s["index"], s["phase"], s["status"]) for s in segments]
        check(False, ("退出或写入结果不明，保留已报告的操作序号，不自动重试", progress))
    check(host["kind"] == "portable" and host["qt"] == "5.15.2"
          and host["scene"] == record["scene"] and host["scale"] == float(record["scale"]), "runtime")
    for key in plain:
        if key not in ("final", "changes", "levels"):
            check(host[key] == plain[key], key)
    check(host["delivery"] == [2, 2, 0] and host["focus"] and not host["held"] and not host["grab"], "delivery")
    check(host["reserve"] == host["reserveEnd"] and not host["otherChanged"]
          and host["pending"] == host["draft"] and not host["inconsistent"], "other work")
    samples = host["samples"]
    check(len(samples) == 174 and samples[0][2] and not samples[-1][2]
          and sum(a[2] and not b[2] for a, b in zip(samples, samples[1:])) == 2, "two user strokes")
    check(all(a == b == value and focus and buttons == int(down) and not grab
              for a, b, down, focus, buttons, value, grab in samples), "user state")
    check(len({s[0] for s in samples}) >= 35, "user movement")
    expected = deepcopy(plain["initial"])
    r, c = record["reference"]["user"]
    expected[r][c] = samples[-1][0]
    check(plain["final"] == expected and not plain["changes"], "unplanned baseline write")

    # 先核实授权文本仅包含样本几何、源格和动作。越界组主动给出同值的错误格或重复目标。
    order, actions = case["order"], case["actions"]
    wrong = name in ("duplicate", "wrongCell", "mixedOrigin")
    if name == "mixedOrigin":
        first, second = (paths[i] for i in order)
        r, c = first["cell"]
        check(first["cell"] == second["cell"] and first["start"] != second["start"]
              and plain["initial"][r][c] == plain["reserve"][r][c], "cross-workbook control")
    interrupted = name in ("restore", "rebind")
    fields = []
    for i, idx in enumerate(order):
        path = paths[idx]
        r, c = path["cell"]
        if name == "wrongCell" and i == 1:
            other = (r + 1) % len(expected)
            check(expected[r][c] == expected[other][c], "unequal control")
            r = other
        fields.extend(path["start"] + path["end"] + [r, c, actions[i]])
    check(case["grant"] == "series-" + "-".join(map(str, fields)), "grant")
    check((len(set(order)) < len(order)) == (name == "duplicate"), "duplicate")
    started = 0 if wrong else 1 if interrupted else len(order)
    stopped = started < len(order)
    check(series["kind"] == "series" and series["requested"] == len(order)
          and series["status"] == ("stopped" if stopped else "complete")
          and series["started"] == started, "series")
    check(len(segments) == started + int(stopped), "segment count")
    if stopped:
        slot, phase, reasons = {
            "restore": (1, "recheck", {"takeover", "conflict"}),
            "rebind": (1, "recheck", {"structure", "rebound", "scope"}),
            "duplicate": (2, "prepare", {"overlap"}),
            "wrongCell": (1, "prepare", {"scope"}),
            "mixedOrigin": (1, "prepare", {"different_source"}),
        }[name]
        refused = segments[-1]
        check(not refused["attempts"] and not refused["writes"] and not refused["frames"]
              and not refused["published"], "late stop")
        check(refused["index"] == slot and refused["phase"] == phase and refused["status"] in reasons,
              ("stop location", refused["index"], refused["phase"], refused["status"]))

    # 全量原件的预期来自未加载插件的独立运行。逐笔核对两路动作，再用工作台采样判断发布与逆向写。
    journal, times = [], []
    timeline = [[s[0], s[1], s[2], s[4]] for s in samples]
    position = 0
    for i in range(started):
        segment, path = segments[i], paths[order[i]]
        r, c = path["cell"]
        before, after = expected[r][c], path["frames"][-1][0]
        check(before != after and segment["frames"] == path["frames"], ("native frames", i))
        active = [x for x in segment["primary"] if x[2] and x[3] == 1]
        check(len(active) == len(segment["primary"]) == len(segment["frames"]) == segment["overlap"]
              and len({x[0] for x in active}) >= 4, ("overlap", i))
        # 两端计时器步调各异，允许重复取到同一帧。主端状态必须按顺序在原生采样中出现。
        for point in active:
            while position < len(timeline) and timeline[position] != point:
                position += 1
            check(position < len(timeline), ("primary trajectory", i))
            times.append(position)
        action = actions[i]
        values = ([after], [after, before], [])[action]
        check(segment["index"] == i and segment["phase"] == ("committed", "undo", "input")[action]
              and segment["status"] == ("observed", "reversed", "cancelled")[action]
              and segment["attempts"] == len(values) and segment["published"] == bool(values)
              and [x[0] for x in segment["writes"]] == values, ("outcome", i))
        for value in values:
            journal.append([r, c, expected[r][c], value])
            expected[r][c] = value
    check([x[:4] for x in host["changes"]] == journal, "independent write sequence")
    check(all(x[5:] == [True, True, 1] for x in host["changes"]), "owner at publication")
    check(host["final"] == expected, "whole workspace")
    levels = [expected[p["cell"][0]][p["cell"][1]] for p in paths[:-1]]
    check(host["levels"] == levels + [plain["levels"][-1]], "rendered values")
    if interrupted:
        tick, prior, now, old, middle, visible, source = host["interruption"]
        check(times[0] < tick <= times[-1] and tick < host["changes"][0][4] and prior == paths[order[1]]["cell"][0]
              and old == visible == source, "takeover timing")
        check((prior == now and middle != old) if name == "restore" else
              (prior != now and middle == old), "takeover evidence")
    else:
        check(not host["interruption"], "unexpected takeover")
    return {"started": started, "writes": len(journal), "stopped": stopped}


def validate(record):
    """按进程、真实操作和写入分别统计，保留完整对照。"""
    ref = record["reference"]
    require(record["platform"] == "offscreen" and ref["scene"] == record["scene"]
            and ref["kind"] == "reference" and ref["scale"] == float(record["scale"]), "reference runtime")
    require(len({tuple(p["cell"]) for p in ref["paths"]}) == 3 and
            all(p["clear"] and len(p["frames"]) == 14 and all(x[2] for x in p["frames"][:-1])
                and not p["frames"][-1][2] for p in [*ref["paths"], ref["backup"]]), "reference trajectory")
    expected = ("publish", "backward", "mixed", "preview", "restore", "rebind", "duplicate", "wrongCell", "mixedOrigin")
    require(tuple(row["name"] for row in record["cases"]) == expected, "case coverage")
    counts = Counter()
    for case in record["cases"]:
        details = confirm(record, case)
        counts.update(details)
    record["verified"] = counts
    return record


if __name__ == "__main__":
    print(json.dumps(validate(json.load(sys.stdin)), allow_nan=False, separators=(",", ":")))
