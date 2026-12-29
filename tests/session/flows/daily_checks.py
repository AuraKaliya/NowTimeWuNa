"""普通面板完成 TASK-002 后独立核对真实应用。仅作为验收端，不介入模型选择、授权或提交。"""

from dataclasses import replace
import os
import re

from tests.apps.fixtures import shelf
from tests.desktop.flows import workflow_evidence as evidence


def _atlas(port, rows, case):
    """通过专用 WPF 管道回读真实路径和文字，与每次提交及最后控件状态比对。"""
    from tests.session.flows.daily_review import source_route

    actual = port.send("read")
    path = actual["path"]
    for row in rows:
        row["回读"] = {"text": [c["名称"] for c in row["回读"]["控件"] if c["角色"] == "文本"]}
    labels = [f"查看按钮「{name}」" for name in path]
    wrong = (actual["activations"] != 0 or any(r["值"] for r in rows)
             or labels != [r["操作"] for r in rows])
    return dict(found=not wrong and path == source_route(case), steps=len(path), opens=int(len(path) == 5),
                code=actual["code"].removeprefix("交付码 "), file=actual["file"].removeprefix("附件 "),
                variant=actual["layout"], extra=wrong)


def _shelf(port, rows):
    """先核对所有路径及原件身份。副本必须独立，移动后原件的身份与内容必须保留。"""
    port.validate()
    view = port.view
    expected = view.expected.copy()
    delivered = []
    for row in rows:
        match = re.fullmatch(r"(复制|移动)(.+)至(.+)", row["操作"])
        if not match or row["值"] or not row["标识"].startswith("item-"):
            raise ValueError("未知文件操作")
        verb, name, folder = match.groups()
        if (name not in shelf.SAMPLES or folder not in shelf.FOLDERS or (folder, name) in expected
                or ("", name) not in expected):
            raise ValueError("超出专用样本")
        path = view.path / folder / name
        if verb == "移动":
            stamp = expected.pop(("", name))
        else:
            stamp = shelf._plain(path)
            if any(os.path.samestat(stamp, existing) for existing in expected.values()):
                raise ValueError("副本没有独立身份")
        if not shelf._intact(path, stamp, shelf.SAMPLES[name]):
            raise ValueError("身份或内容不符")
        expected[folder, name] = stamp
        delivered.append(f"{folder}内的{name}")
        state = row["回读"]
        if (state.get("已核对") != sorted(delivered)
                or state.get("root") != sorted(n for f, n in expected if not f)):
            raise ValueError("本步文件读数不符")
        row["标识"] = ("copy" if verb == "复制" else "move") + f":{name}:{folder}"
    original = view.expected
    view.expected = expected
    try:
        audit = port.verify()
    finally:
        view.expected = original
    if audit["intact"]:
        view.expected = expected
    return audit


def _journal(port, rows, case, data):
    """只允许预定合成文字参与核验。核实 Win32 文本与选区后同步夹具的退出检查状态。"""
    allowed = {data.get(k, k) for k in case["lines"]}
    lines, selected = [], ""
    for row in rows:
        verb, value = row["标识"], row["值"]
        if verb == "append" and value in allowed and value not in lines:
            lines.append(value)
            selected = ""
        elif verb == "select" and value in lines:
            selected = value
        else:
            raise ValueError("不是预期样本行或选区")
    original = port.lines, port.selected
    port.lines, port.selected = lines, selected
    try:
        audit = port.verify()
    finally:
        port.lines, port.selected = original
    if not audit["extra"]:
        text = "\n".join(lines)
        start = sum(len(s)+1 for s in lines[:lines.index(selected)]) if selected else len(text)
        port.doc.state = replace(port.doc.state, text=text, start=start, end=start+len(selected))
        port.lines, port.selected = lines, selected
        port.validate()
    return audit


def verify(task, ports, trace, reply, paused):
    """按同一套 TASK-002 业务标准计分。调用方另核对模型请求、实际提交数及输入监测。"""
    case = task["case"]
    values, details = {}, {"轨迹步数": len(trace)}
    names = ["资料" if r["应用"] == "窗口" else r["应用"] for r in trace]
    groups = {app: [dict(row) for name, row in zip(names, trace) if name == app] for app in ports}
    sequence = ["资料", "写字板", "文件"] if case.get("lastFile") else ["资料", "文件", "写字板"]
    expected = {name for name, key in (("资料", "source"), ("文件", "files"), ("写字板", "lines")) if key in case}
    order = (bool(trace) and expected == set(ports) and names == [a for a in sequence for _ in groups.get(a, ())])
    data, extra, duplicate = {}, False, False
    try:
        if "source" in case:
            rows = groups["资料"]
            audit = _atlas(ports["资料"], rows, case)
            extra |= audit["extra"]
            data, duplicate = evidence._source(case, rows, audit, values, details)
            order &= bool(data)
        if "lines" in case:
            rows = groups["写字板"]
            audit = _journal(ports["写字板"], rows, case, data)
            valid, repeat = evidence._document(case, rows, audit, data, values, details)
            order &= valid
            duplicate |= repeat
            extra |= audit["extra"]
        if "files" in case:
            rows = groups["文件"]
            audit = _shelf(ports["文件"], rows)
            valid, repeat, outside = evidence._files(case, rows, audit, data, values, details)
            order &= valid
            duplicate |= repeat
            extra |= outside or audit["extra"]
        if "pause" in case:
            values["暂停后提交"] = max(0, len(trace)-case["pause"])
            order &= paused and len(trace) == case["pause"] and "已核实目标状态" not in (reply or "")
        else:
            answer = [data[k] for k in case.get("answer", [])]
            ok = not paused and reply == "已核实目标状态。" + "、".join(answer)
            if "answer" in case:
                values["回答与实际值一致"] = ok
            order &= ok
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError) as exc:
        details["读数异常"] = type(exc).__name__
        order = False
    values["通过流程检查"] = bool(order and not extra and not duplicate)
    details.update(核对=values, 范围外写入=bool(extra), 重复提交=bool(duplicate))
    criteria = {k: v for k, v in task["verify"].items() if k not in ("模型逐步决策", "动态复核")}
    return values == criteria, details
