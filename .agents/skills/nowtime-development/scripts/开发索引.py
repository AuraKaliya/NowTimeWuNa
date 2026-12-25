"""在当前 NowTime 工作副本内创建开发记录，并从各专题的记录生成本地索引。"""

import argparse
import re
from pathlib import Path
from urllib.parse import quote

SKILL = Path(__file__).resolve().parents[1]
RECORDS = SKILL.parents[2] / "本地开发记录"
INDEX = RECORDS / "开发索引.md"
BANNER = "<!-- 由 nowtime-development 从各专题的开发记录.md 生成 -->"
ACTIVE = ("讨论中", "待确认计划", "实施中", "验证中", "整体审查", "已暂停")
CLOSED = ("已完成", "已终止")


def field(body: str, key: str, file: Path) -> str:
    """要求阶段与下一步各有一行，避免错误状态进入索引。"""
    values = re.findall(rf"^\*\*{key}\*\*[ \t]+(.+)$", body, re.MULTILINE)
    if len(values) != 1 or not values[0].strip():
        raise ValueError(f"{file} 应有唯一且非空的「{key}」")
    return values[0].strip()


def collect() -> tuple[str, set[str]]:
    """按专题读取真实状态，检查遗漏、同名与归档位置，再生成可跳转的列表。"""
    names = set()
    lines = [BANNER, "# NowTime 开发索引", "", "阶段和下一步在各专题的开发记录中维护。"]
    for group, allowed in (("进行中", ACTIVE), ("已完成", CLOSED)):
        lines.extend(["", f"## {group}", "", "| 专题 | 阶段 | 下一步 |", "| --- | --- | --- |"])
        folder = RECORDS / group
        for directory in sorted(folder.glob("*/")):
            file = directory / "开发记录.md"
            name = directory.name
            if name.casefold() in names:
                raise ValueError(f"专题重名 {name}")
            names.add(name.casefold())
            body = file.read_text(encoding="utf-8-sig")
            stage = field(body, "阶段", file)
            action = field(body, "下一步", file).replace("|", r"\|")
            if stage not in allowed:
                raise ValueError(f"{file} 的阶段「{stage}」与所在目录不符")
            url = quote(file.relative_to(RECORDS).as_posix())
            label = name.replace("[", r"\[").replace("]", r"\]")
            lines.append(f"| [{label}]({url}) | {stage} | {action} |")
    return "\n".join(lines) + "\n", names


def create(name: str, names: set[str]) -> None:
    """仅在进行中目录创建一个全新专题，保留已有记录。"""
    if (
        not name or name != name.strip() or name.endswith(".")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or Path(name).is_reserved()
        or name.casefold() in names
    ):
        raise ValueError("请使用未被占用的单个有效专题名")
    template = (SKILL / "assets" / "开发记录.md").read_text(encoding="utf-8")
    directory = RECORDS / "进行中" / name
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "开发记录.md").write_text(template.replace("{{专题}}", name), encoding="utf-8")


def main() -> None:
    """显式选择建档、刷新或只读检查，拒绝覆盖手写索引。"""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--new", metavar="专题", help="建立本地开发记录并刷新索引")
    mode.add_argument("--update", action="store_true", help="从所有开发记录刷新索引")
    mode.add_argument("--check", action="store_true", help="只读检查记录和索引是否一致")
    args = parser.parse_args()

    try:
        content, names = collect()
        previous = INDEX.read_text(encoding="utf-8-sig") if INDEX.exists() else ""
        if args.check:
            if not previous and not names and not INDEX.exists():
                print("尚无本地专题")
                return
            if previous != content:
                raise ValueError("记录和索引不一致，请检查后用 --update 刷新")
        else:
            if INDEX.exists() and not previous.startswith(BANNER):
                raise ValueError("检测到手工索引，已保留原文件，请先核对其内容")
            if args.new is not None:
                create(args.new, names)
                content, names = collect()
            if content != previous:
                RECORDS.mkdir(parents=True, exist_ok=True)
                INDEX.write_text(content, encoding="utf-8")
        print(f"开发索引与 {len(names)} 项记录一致")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
