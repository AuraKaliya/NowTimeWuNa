"""用户保存过的技能可在本机复盘。仅留有限修订与完成计数，不写对话、文件、时间点或错误原文。"""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from time import monotonic

from nowtime.application.ports import settings

VERSIONS = 5
RESULTS = 128
ADVICE = {
    "已核实": "保留当前方案。换目标或版本后仍需核对现场。",
    "已中断": "保留用户当前操作，先确认已发步骤的结果。",
    "未完成": "核对版本、目标与依赖，必要时换目标或重新示范。",
    "待核实": "先回读结果和受保护状态，结果不明时不要重复提交。",
}


def signature(data):
    """名称和版本相同也要核对每一步。摘要不复用授权或运行对象。"""
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def prior(cfg, skill):
    """历史仅跟随有效的当前版本，拒绝其它记录借用同名技能。"""
    key = signature(skill.export())
    for row in cfg.skill_versions[:32]:
        if isinstance(row, dict) and row.get("current") == key and isinstance(row.get("earlier"), list):
            return row["earlier"][:VERSIONS]
    return []


def revise(cfg, before, after):
    """改名仍保留本技能的历史。删除和超出容量时同步删除相应复盘。"""
    versions, results = cfg.skill_versions, cfg.skill_results
    if not before:
        return versions, results
    snapshots = [before.export(), *prior(cfg, before)]
    key = signature(snapshots[0])
    versions = [v for v in versions if isinstance(v, dict) and v.get("current") != key]
    if after:
        versions.insert(0, dict(current=signature(after.export()), earlier=snapshots[:VERSIONS]))
        snapshots = snapshots[VERSIONS:]
    expired = {signature(row) for row in snapshots}
    results = [v for v in results if isinstance(v, dict) and isinstance(v.get("key"), str) and v["key"] not in expired]
    return versions[:32], results[:RESULTS]


@dataclass(frozen=True)
class Trial:
    """引用原始任务对象，结果即使晚到也不能归给下一轮。"""

    skill: object
    task: object
    started: float
    generation: int


def begin(owner, skill, task):
    """只记录准确采用的已保存版本，未采纳的建议或临时参数不计入。"""
    rows = getattr(owner.cfg, "skills", None)
    if isinstance(rows, list) and rows.count(skill.export()) == 1:
        owner.session.skill_trial = Trial(skill, task, monotonic(), owner.generation)


def finish(owner, event, *, session=None):
    """只结算一次。以任务的回读状态为准，文字回复与请求受理均不算完成。"""
    s = session or owner.session
    trial = getattr(s, "skill_trial", None)
    if not isinstance(trial, Trial):
        return
    s.skill_trial = None
    skill, task = trial.skill, trial.task
    count = len(skill.steps)
    if hasattr(task, "steps"):
        done = sum(step.satisfied for step in task.steps)
        missing = next((i for i, step in enumerate(task.steps, 1) if not step.satisfied), 0)
        pending = any(step.issued and not step.satisfied for step in task.steps)
    else:
        done = task.index
        missing = done + 1 if done < count else 0
        pending = False
    receipt = getattr(owner.action_fence, "last", None)
    if task.plan and receipt and task.plan.action_id == receipt.action_id:
        pending |= receipt.submission != "未发出" and receipt.effect != "已满足"
    if event == "cancel" or owner.generation != trial.generation:
        state = "已中断"
    elif event == "result" and done == count:
        state = "已核实"
    else:
        state = "待核实" if pending else "未完成"
    cfg = owner.cfg
    if cfg.skills.count(skill.export()) != 1:
        return
    row = dict(key=signature(skill.export()), state=state, done=done, missing=missing,
               seconds=min(86400, max(0, round(monotonic()-trial.started))))
    rows = [row, *cfg.skill_results[:RESULTS-1]]
    try:
        settings.save(replace(cfg, skill_results=rows), owner.prefs_path)
    except OSError:
        if not owner.closing:
            owner.panel.add("复盘未能保存。实际操作结果不受影响。", "hint")
        return
    cfg.skill_results = rows


def history(cfg, skill):
    """仅展示可独立校验的枚举、步号和耗时，损坏行不能影响当前任务。"""
    key = signature(skill.export())
    count = len(skill.steps)
    return [v for v in cfg.skill_results[:RESULTS] if isinstance(v, dict) and v.get("key") == key
            and type(v.get("state")) is str and v["state"] in ADVICE
            and type(v.get("done")) is int and 0 <= v["done"] <= count
            and type(v.get("missing")) is int and 0 <= v["missing"] <= count
            and (v["done"] == count) == (v["missing"] == 0)
            and (v["state"] != "已核实" or v["done"] == count)
            and type(v.get("seconds")) is int and 0 <= v["seconds"] <= 86400]


def summary(cfg, skill):
    """复盘只给出核实或修订方向，不自动重试、增权或覆盖已保存方案。"""
    rows = history(cfg, skill)
    if not rows:
        return "该版本还没有运行记录。"
    last = rows[0]
    passed = sum(item["state"] == "已核实" for item in rows)
    step = f" · 第 {last['missing']} 步尚未核实" if last["missing"] else ""
    return (f"第 {skill.revision} 版 · 已核实 {passed}/{len(rows)} 次 · 最近{last['state']}，"
            f"用时约 {last['seconds']} 秒{step}。{ADVICE[last['state']]}")


def compare(cfg, skill, earlier):
    """只为明确未完成的版本定位首个未满足项及有核实记录的同源旧版。"""
    rows = history(cfg, skill)
    if not rows or rows[0]["state"] != "未完成" or not rows[0]["missing"]:
        return None, None
    index = rows[0]["missing"] - 1
    for old in earlier:
        head, current = old.steps[0], skill.steps[0]
        if (type(head) is not type(current) or head.version != current.version or head.scale != current.scale
                or old.generic and head.source != current.source or old.provider != skill.provider
                or old.steps == skill.steps or old.revision >= skill.revision):
            continue
        previous = history(cfg, old)
        if previous and previous[0]["state"] == "已核实":
            return index, old
    return index, None
