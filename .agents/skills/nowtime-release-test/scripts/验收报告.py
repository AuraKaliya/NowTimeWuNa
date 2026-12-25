"""从已审查记录生成离线索引，不执行产品、登记发布或推断验收通过。"""

import argparse
import json
import re
from html import escape
from pathlib import Path
from urllib.parse import quote


def text(value):
    """将外部记录转换成只显示文本的 HTML。"""
    return escape(str(value), quote=True)


def digest(value):
    """只用完整的交付清单摘要识别候选。"""
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("需要完整候选摘要")
    return value


def evidence(folder, value):
    """附件必须是本版本内可读取的相对文件，禁止链接到外部位置。"""
    if not isinstance(value, str) or not value.strip() or ":" in value or Path(value).is_absolute():
        raise ValueError("无效的证据位置")
    file = (folder / value).resolve()
    if not file.is_relative_to(folder) or not file.is_file():
        raise ValueError("证据缺失或越界")
    url = quote(file.relative_to(folder).as_posix())
    return f'<a href="{url}">原始证据</a>'


def render(folder, plan):
    """按候选和用例明确关联每次尝试，保留各轮历史和共享的运行编号。"""
    selected = plan["candidate"]
    if selected is not None:
        digest(selected)
    items = {}
    for item in plan["items"]:
        key = item["id"]
        if not key or key in items or type(item["required"]) is not bool:
            raise ValueError("用例标识重复或必测性不明确")
        items[key] = item
    history, current, seen, runs = [], {}, set(), set()
    for row in plan["reviews"]:
        candidate = digest(row["candidate"])
        key = row["item"]
        identity = candidate, row["round"], key, row["attempt"]
        if identity in seen or type(row["current"]) is not bool:
            raise ValueError("尝试重复或缺少审查标记")
        seen.add(identity)
        status = row["status"]
        if status not in ("实测通过", "复用", "失败", "阻塞", "未执行", "待复核"):
            raise ValueError("结论无效")
        link = evidence(folder, row["evidence"])
        if status in ("实测通过", "复用", "失败") and not row["run"]:
            raise ValueError("缺少实际运行编号")
        if candidate == selected:
            if row["run"] and status != "复用":
                runs.add(row["run"])
            if row["current"]:
                if key not in items or key in current:
                    raise ValueError("当前结论缺少计划项或存在冲突")
                current[key] = status
        cells = [candidate, row["round"], key, row["attempt"], row["run"], status]
        history.append("<tr>" + "".join(f"<td>{text(x)}</td>" for x in cells) + f"<td>{link}</td></tr>")
    summary = []
    for key, item in items.items():
        need = "必测" if item["required"] else "可选"
        status = current.get(key, "未执行")
        summary.append(f"<tr><td>{text(key)}</td><td>{text(item['goal'])}</td><td>{need}</td><td>{status}</td></tr>")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>NowTime 验收记录</title>
<style>body{{font:16px/1.6 system-ui;margin:3vw;color:#163049}}h1{{font-size:1.45rem}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;vertical-align:top;
padding:.5em;border-bottom:1px solid #cedae3}}th{{background:#eef4fa}}
p,td{{overflow-wrap:anywhere}}div{{overflow:auto}}div table{{min-width:720px}}div td:first-child{{max-width:12em}}</style>
<h1>NowTime {text(plan["version"])} 验收记录</h1>
<p>计划修订 {text(plan["revision"])} · 选定候选 {text(selected or "待登记")}</p>
<p>计划 {len(items)} 项 · 当前结论 {len(current)} 项 · 本候选记录的独立运行 {len(runs)} 次</p>
<table><tr><th>用例</th><th>目标</th><th>范围</th><th>当前结论</th></tr>{''.join(summary)}</table>
<h2>各轮尝试</h2><div><table><tr><th>候选</th><th>轮次</th><th>用例</th>
<th>尝试</th><th>运行</th><th>结论</th><th>依据</th></tr>{''.join(history)}</table></div>
<p>原始记录和整体审查决定验收范围。此页不作自动发布判定。</p></html>"""


def main():
    """校验通过后更新生成的报告，不改写原始记录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder.resolve()
    plan = json.loads((folder / "测试计划.json").read_text(encoding="utf-8-sig"))
    html = render(folder, plan)
    target = folder / "测试报告.html"
    if target.is_symlink():
        raise ValueError("报告必须是普通文件")
    target.write_text(html, encoding="utf-8")
    print(target.name)


if __name__ == "__main__":
    main()
