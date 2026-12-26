"""乌娜分层回归入口。默认按工作区改动选测 L0 至 L2，显式选择高层与资源后才可实测。"""

import argparse
import json
import sys

from . import features, records
from .planning import NoChange, Selection, build


def arguments(argv):
    """兼容 PowerShell 数组和逗号列表。运行、预览、重试和只读复核互斥。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--list", action="store_true")
    action.add_argument("--review")
    action.add_argument("--retry-failed")
    action.add_argument("--full", action="store_true")
    for option in ("feature", "task", "case", "method"):
        parser.add_argument("--" + option, action="append", default=[])
    parser.add_argument("--base")
    parser.add_argument("--changed", action="store_true")
    levels = parser.add_mutually_exclusive_group()
    levels.add_argument("--level", type=int, choices=range(5))
    levels.add_argument("--max-level", type=int, choices=range(5))
    levels.add_argument("--quick", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--typing", action="store_true")
    modes.add_argument("--pair", action="store_true")
    for option in ("online", "desktop", "apps", "device", "plan-only", "json", "details"):
        parser.add_argument("--" + option, action="store_true")
    parser.add_argument("--budget", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    return parser.parse_args(argv)


def _values(seq):
    """去除标识两侧空格，重复或空标识留给选择器报错。"""
    return tuple(word.strip() for field in seq for word in field.split(","))


def prepare(args):
    """重试只借用失败项的身份和输入条件，不接受扩大原计划或继承授权。"""
    grants = tuple(k for k in ("online", "desktop", "apps", "device") if getattr(args, k))
    common = dict(repeat=args.repeat, grants=grants, budget=args.budget)
    explicit = any((args.feature, args.task, args.case, args.method, args.base, args.changed, args.full))
    if args.retry_failed:
        if explicit or args.typing or args.pair or args.level is not None or args.max_level is not None or args.quick:
            raise ValueError("按失败记录复测不能另行指定范围或输入条件")
        retry = records.retry_targets(args.retry_failed)
        groups = retry["batches"]
        targets = {"tasks": set(), "cases": set(), "methods": set()}
        for b in groups:
            targets[{"case": "cases", "offline": "methods"}.get(b["kind"], "tasks")].update(b["ids"])
        selection = Selection(**{k: tuple(sorted(v)) for k, v in targets.items()},
                              levels=tuple(sorted({b["level"] for b in groups})),
                              inputs=tuple(sorted({b["typing"] for b in groups})), **common)
        return build(selection, retry)
    maximum = 1 if args.quick else 2 if args.max_level is None else args.max_level
    levels = tuple(range(1, maximum + 1)) if args.level is None else ((args.level,) if args.level else ())
    base = args.base or ("HEAD" if args.changed or not explicit else "")
    return build(Selection(features=_values(args.feature), cases=_values(args.case), tasks=_values(args.task),
                           methods=_values(args.method), full=args.full, base=base, levels=levels,
                           inputs=(False, True) if args.pair else (args.typing,), **common))


def display(plan, rows, summary, args):
    """摘要分别显示已选范围、层外项目和受阻原因；详细 JSON 保留所有关联理由。"""
    if args.json:
        print(json.dumps(dict(plan=plan, results=rows, summary=summary), ensure_ascii=False, indent=2))
        return
    label = plan.get("id", "仅预览")
    print(f"{label}  {plan['source']['commit'][:12]}  {'完整范围' if plan['full'] else '定向'}"
          f"  L0 已核对清单及 {plan['static']} 个文件  重复 {plan['repeat']}  请求上限 {plan['budget']}")
    if plan["parent"]:
        print("复测来源", plan["parent"])
    if plan["base"]:
        print("影响分析", plan["base"][:12], len(plan["paths"]), "个路径")
    if plan["features"]:
        print("功能", " ".join(plan["features"]))
    if plan["skills"]:
        print("技能", " ".join(plan["skills"]))
    for warning in plan["warnings"]:
        print("注意", warning)
    for group in plan["batches"]:
        ids = group["ids"]
        name = " ".join(ids) if group["level"] >= 3 else f"{len(ids)} 项"
        mode = "持续输入" if group["typing"] else ""
        missing = "缺少 " + ", ".join(group["missing"]) if group["missing"] else ""
        print(f"L{group['level']} {group['kind']}", mode, name, " ".join(group["resources"]), missing)
        if args.details and group["kind"] == "offline":
            for key in ids:
                print(" ", key, "、".join(plan["reasons"][key]))
    if plan["outside"]:
        print("层外未选", " ".join(f"L{g['level']} {g['kind']}×{len(g['ids'])}" for g in plan["outside"]))
    if summary is None:
        return
    if summary.get("historical"):
        print("历史摘要。代码已变化，仅检查原计划与尝试记录，未重新判定外部原件。")
    if summary["changed"]:
        print("测试期间工作树变化，无法确认受测版本")
    for (_, group), row in zip(records.attempts(plan), rows, strict=True):
        if not row["ok"]:
            missing = [k for k in group["ids"] if k not in row["passed"]]
            print(f"轮次 {row['attempt']} {group['kind']}", row.get("reason", "未通过"),
                  " ".join(missing if args.details else missing[:6]))
            for method, (error, location) in row.get("locations", {}).items():
                print(method, error, location)
            if args.details:
                for key, issue in row.get("issues", {}).items():
                    print(key, issue)
    for name, group in summary["stability"].items():
        print(f"{name}  首次通过 {group['first']}/{group['total']}  每轮均通过 {group['consistent']}/{group['total']}")
    if summary.get("outcomes") or any(b["level"] >= 3 for b in plan["batches"]):
        for name, states in summary.get("conditions", {}).items():
            print(name, "通过", states.get("passed", 0), "失败", states.get("failed", 0),
                  "受阻", states.get("blocked", 0), " ".join(f"{k} {v}" for k, v in
                                                    summary.get("outcomes", {}).get(name, {}).items()))
        pair = summary.get("paired", {})
        if pair.get("total"):
            print("两种输入均通过", pair["consistent"], "/", pair["total"])
        if summary.get("events"):
            print("监测事件", " ".join(f"{k} {v}" for k, v in summary["events"].items()))
    if summary.get("unknown_requests"):
        print("异常批次的调用量未确认，已记录数不代表最终账单")
    links = summary.get("offline_evidence")
    if links and any(b["level"] <= 2 for b in plan["batches"]):
        print("任务关联离线方法齐全", sum(v == "齐全" for v in links.values()), "/", len(links),
              "（非实测完成数）")
    counts = summary["counts"]
    print("通过", counts.get("passed", 0), "失败", counts.get("failed", 0), "受阻", counts.get("blocked", 0),
          "已记录请求", summary["requests"], "退出码", summary["exit"])


def main(argv=None):
    """预览不产生记录，复核不启动受测程序，执行受阻和完整性错误分别返回 2、3。"""
    args = arguments(argv)
    if args.list:
        names = features.listing()
        print(json.dumps(names, ensure_ascii=False, indent=2) if args.json else
              "\n".join(f"{name:<18} {title}" for name, title in names.items()))
        return 0
    if args.review:
        plan, rows, summary = records.review(args.review)
    else:
        try:
            plan = prepare(args)
        except NoChange as exc:
            print(json.dumps(dict(plan=None, reason=str(exc)), ensure_ascii=False) if args.json else str(exc))
            return 0 if args.plan_only else 2
        if args.plan_only:
            display(plan, [], None, args)
            return 0
        if not __debug__:
            raise ValueError("优化模式下不执行测试")
        plan, rows, summary = records.execute(plan)
    display(plan, rows, summary, args)
    return summary["exit"]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("测试已中断，请核对目标实际状态和退出情况。", file=sys.stderr)
        sys.exit(2)
    except (ValueError, KeyError, TypeError, OSError, SyntaxError, ImportError) as exc:
        print("无法生成或核对测试记录", str(exc), file=sys.stderr)
        sys.exit(3)
