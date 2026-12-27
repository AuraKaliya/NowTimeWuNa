"""在独立进程对照未加载扩展的原始轨迹和宿主实际写入。明确列出越界联动及结果不明。"""

from collections import Counter
from copy import deepcopy
import json
import sys


def check(condition, reason):
    """可复验门槛不依赖解释器优化选项。"""
    if not condition:
        raise ValueError(reason)


def confirm(row, plain, scale, policy):
    """逐个核实作品、主端输入和第二路处理状态。禁止用插件的成功码替代独立观察。"""
    scene, host, peer = row["scene"], row["host"], row["plugin"]
    issue = scene//100

    def require(test, label):
        """给失败场景保留可定位的编号和阶段。"""
        check(test, (scene, row["grant"], peer["status"], label))

    require(host["scale"] == plain["scale"] == scale, "scale")
    require(peer["index"] == 0, "segment")
    require(peer["wholeWorkVerified"] is False, "unjustified whole-work guarantee")
    if policy != "reject":
        grant = plain["start"] + plain["end"] + plain["source"] + [policy]
        require(row["grant"] == "drag-" + "-".join(map(str, grant)), "grant")
    if issue != 39:
        require(host["replaced"] == plain["replaced"], "replaced")
    for key in ("kind", "initial", "reference", "start", "end", "tool", "source",
                "buttons", "grab", "focus", "held", "paintWrites", "editor", "peers", "draft"):
        require(host[key] == plain[key], key)
    require(not host["grab"] and not host["buttons"], "stuck")
    require(host["appEvents"][0] >= 2 and host["appEvents"][1] == 0, "private mouse leaked")
    if issue != 29:
        require(host["appEvents"] == plain["appEvents"] and host["samples"] == plain["samples"], "events")
    if issue == 29:
        # 提交后主动退出，主端只有前半段。只与同一时段的单路前缀比较。
        n = len(host["samples"])
        require(4 <= n < len(plain["samples"]) and host["samples"] == plain["samples"][:n], "early exit")
    elif issue != 18:
        samples = host["samples"]
        require(len(samples) == 42 and all(x[2] and x[4] == 1 for x in samples[:-1]), "hold")
        require(not samples[-1][2] and not samples[-1][4] and len({x[0] for x in samples}) >= 35, "release")
        require(all(x[0] == x[1] == x[5] for x in samples), "user commit")
    else:
        require(host["held"] == [[1000, False, False, False, 1]]*3, "arrow hold")
    if issue != 53:
        require(host["outside"] == plain["outside"], "collateral")
    ref = plain["reference"]
    require(len(ref) == 14 and all(step[2] for step in ref[:-1]) and not ref[-1][2], "reference")
    r, c = host["source"]
    old, new = host["initial"][r][c], ref[-1][0]
    actual = [x["value"] for x in host["journal"]]
    expected = deepcopy(plain["grid"])
    status, attempts = peer["status"], peer["attempts"]
    if attempts:
        stages = [s["phase"] for s in peer["impact"] if not s["reason"]]
        require(stages[:4] == ["prepare", "recheck", "publish", "publish"], "missing preflight")
        if attempts == 2:
            require(stages[4:] == ["undo", "undo"], "missing reverse preflight")
        require(all(s["checked"] > 0 and s["models"] > 0 for s in peer["impact"] if not s["reason"]),
                "empty preflight")
    if issue in (19, 20, 37, 38, 39, 40, 42, 43, 44, 45, 47, 48, 52):
        # 替换可发生在首次发现前、手势中或第一次提交后。不能以回调数量相同推断安全。
        if issue not in (40, 52):
            require(host["replaced"], "missing replacement")
        phase = {38: "publish", 39: "undo"}.get(issue, "prepare")
        reason = {19: "receiver", 20: "receiver", 40: "count"}.get(issue, "delivery")
        require(status == "listener" and peer["phase"] == phase
                and peer["impact"][-1]["reason"] == reason, "effect inspection")
        require(attempts == int(issue == 39), "stale delivery")
    if issue in (49, 50, 51):
        require(status == "filter" and not attempts and not host["paintWrites"], "paint")
        require(peer["phase"] == ("publish" if issue == 51 else "prepare"), "filter timing")
    if issue in (40, 41, 45):
        require(host["draft"] == 912 and peer["impact"][-1]["models"] >= 2, "sibling")
    if issue in (35, 36):
        require(host["draft"] == 909 and status == "structure" and not attempts, "stale mapping")
    if 30 <= issue <= 34:
        scans = peer["coverage"]
        require(scans and all(s["scoped"] for s in scans), "scope")
        require(len(host["peers"]) == (60 if issue == 30 else 128), "sources")
        if issue == 34:
            require(scans[-1]["limited"] and status == "coverage" and not scans[-1]["omittedPairs"], "limit")
        else:
            require(all(not s["limited"] and s["omittedPairs"] > s["checks"] for s in scans), "work")
        if issue == 32:
            require(status == "shared" and scans[0]["otherSources"] == scans[-1]["otherSources"]+1
                    and host["peers"][0][1] == 909, "new shared draft")
        if issue == 33:
            require(status in ("ambiguous", "coverage"), "extra mapping")
        if issue in (30, 31):
            require(all(m[0] == 680 and m[1] == 850+i%100 for i, m in enumerate(host["peers"])), "peers")
            require(all(s["otherSources"] == len(host["peers"]) for s in scans), "classification")
    if 21 <= issue <= 29:
        reason = {21: "dynamic", 22: "dynamic", 23: "item_changed", 24: "item_changed", 25: "occluded",
                  26: "occluded", 27: "occluded", 28: "nested", 29: "exiting"}
        require(status == reason[issue], "reason")
    if policy == "reject" or issue not in (0, 5, 9, 15, 22, 24, 27, 29, 30, 31, 39, 41, 46, 53):
        require(not attempts and not peer["published"] and not peer["writes"], "unexpected write")
        require(host["grid"] == expected and host["journal"] == plain["journal"], "unplanned change")
        require(status not in ("uncertain", "observed", "reversed", "cancelled"), "unearned")
        if issue in (13, 14, 16, 17):
            require(status == "listener", "unknown callback")
        if issue == 18:
            require(status == "primary", "unseen press")
        if issue == 12:
            require(host["editor"] == 851, "lost editor")
        if issue in (4, 10):
            require(host["draft"] == (217 if issue == 4 else 870), "lost draft")
        return "refused_before_write"
    require(old != new and peer["frames"] == ref, "native trajectory")
    active = [p for p in peer["primary"] if p[2] and p[-1] == 1]
    require(len(active) == peer["overlap"] and len({p[0] for p in active}) >= 4, "overlap")
    require(all(x["focus"] and x["buttons"] == 1 and x["user"][2] for x in host["journal"]), "owner")
    if issue in (22, 24, 27, 29, 39):
        require(peer["phase"] == ("committed" if issue == 29 else "undo") and attempts == 1
                and actual == [new] and peer["published"], "late conflict")
        expected[r][c] = new
        if issue == 29:
            expected[3][1] = host["samples"][-1][5]
        result = "exited_committed" if issue == 29 else "undo_blocked"
    elif issue == 9:
        expected[r][c] = 292
        require(attempts == 1 and actual == [new, 292] and status == "takeover", "late user")
        result = "user_retained"
    elif policy == 0:
        expected[r][c] = new
        require(attempts == 1 and status == "observed" and actual == [new], "publish")
        result = "committed"
    elif policy == 1:
        if issue == 15:
            expected[r][3-c] = 614
        require(attempts == 2 and status == "reversed" and actual == [new, old], "reverse")
        result = "reversed"
    else:
        require(not attempts and not actual and status == "cancelled", "cancel")
        result = "cancelled"
    require(host["grid"] == expected and host["target"] == [expected[r][c], expected[r][c], False], "source")
    require(len(peer["writes"]) == attempts and all(p[1] for p in peer["writes"]), "held at publication")
    for entry in host["journal"]:
        image = deepcopy(expected)
        image[3][1] = entry["user"][0]
        image[r][c] = entry["value"]
        if issue == 15 and entry["value"] == new:
            image[r][3-c] = plain["grid"][r][3-c]
        require(entry["grid"] == image, "preserved")
    if issue == 53:
        # 无任何相关信号或过滤器的宿主轮询，保留真实失败，不能计入撤回成功。
        require(plain["outside"] == 293 and host["outside"] == 499 and result == "reversed",
                "polling counterexample")
        return "collateral_change"
    return result


def validate(data):
    """分开统计满足目标、按预期拒绝及仍然失守的对照。"""
    check(data["platform"] == "offscreen", "platform")
    plain = dict(zip(data["scenes"], data["baselines"], strict=True))
    rows = data["reports"]
    check(len(rows) == 112 and len(plain) == len(data["scenes"]) == 78, "coverage")
    check(set(plain) == {r["scene"] for r in rows}, "missing run")
    check({i//100 for i in plain if i >= 3700} == set(range(37,54)), "effect controls")
    required = Counter((i, policy) for i in plain for policy in ((0, 1, 2) if i < 100 else (1,)))
    check(Counter((r["scene"], int(r["grant"].split("-")[-1])) for r in rows[:-4]) == required,
          "missing policy")
    for i, report in enumerate(rows):
        policy = "reject" if i >= len(rows)-4 else int(report["grant"].split("-")[-1])
        report["outcome"] = confirm(report, plain[report["scene"]], float(data["scale"]), policy)
    data["outcomes"] = Counter(r["outcome"] for r in rows)
    check(len({r["grant"] for r in rows[-4:]}) == 4, "invalid grant controls")
    return data


if __name__ == "__main__":
    print(json.dumps(validate(json.load(sys.stdin)), allow_nan=False, separators=(",", ":")))
