"""在当前窗口按来源汇总可见能力。界面文字和资料只提供线索。"""

from collections import Counter
import re
from dataclasses import replace

from nowtime.application.actions.targets import observed
from nowtime.core.observation import DesktopError, Software


def subject(snap):
    """插件决定业务语义。未连接插件时只能使用本机软件身份。"""
    if len(snap.capabilities) == 1:
        return snap.capabilities[0]
    if not snap.capabilities and snap.software:
        return snap.software
    raise DesktopError("请先单独共享可核实来源的软件，或用“查资料”搜索全部软件。")


def version(info):
    """没有版本资源时仍按本机程序修订隔离，不能将未知当作零版本。"""
    return ".".join(map(str, info.version)) or "版本未知"


def notes(snap):
    """为本机资料对话框提供可编辑的依据、做法和验收，结果不会进入执行。"""
    from nowtime.application.ports.registry import resolve
    from nowtime.application.skills.references import Reference

    info = subject(snap)
    base = Reference(software=info.provider, version=version(info) if info.version else "", source="工程观察")
    if isinstance(info, Software):
        from nowtime.application.skills.controls import capture

        # 不抄录窗口标题、文本框、菜单或未获准的属性。值只在用户主动打开草案后展示。
        scope = capture(snap)
        excerpt = "、".join(f"「{k}」为 " + (("是" if v else "否") if type(v) is bool else str(v))
                          for k, v in scope.values[:4])
        return replace(base,
                         name="可见控件与结果核对", category="界面状态",
                         purpose=f"本帧有 {len(scope.values)} 个可重绑的可见状态，摘录前 {min(4, len(scope.values))} 个。{excerpt}",
                         steps="先确认对象与设置的对应关系，区分需要改变和需要保留的状态。请补充工程里的判断依据。",
                         check="分别读回变动和受保护的状态，再检查实际工程结果。",
                         limits="仅观察到可见控件。不能据此判断工程内的从属关系、隐藏内容或操作因果。").validate()
    for plugin in resolve("actions").objects.plugins:
        if plugin.name == info.provider and hasattr(plugin, "project_notes"):
            return replace(base, **plugin.project_notes(info)).validate()
    raise DesktopError("当前专业接口未提供工程关系，可在「资料学习」中手动整理。")


def profile(owner, snap):
    """现场、插件、当前操作条件和文档线索分别展示，不拼接为新的工具。"""
    from nowtime.application.skills import references, library

    s = owner.session
    base = s.collaboration.help(snap)
    if not s.source or s.source.follow or s.source.peers or s.source.monitor:
        return base
    snap = s.collaboration.scoped(snap)
    rows = [base]
    try:
        info = subject(snap)
    except DesktopError:
        rows.append("未核实软件身份。可继续观察，暂不绑定跨窗口技能。")
        return "\n".join(rows)
    if isinstance(info, Software):
        route = "通用控件" if info.generic else "专用窗口，等待对应能力"
    else:
        route = "专业接口"
    rows.insert(0, f"{info.provider} · {version(info)} · {route}")
    count = len({n for group in observed(snap).values() for n in group})
    rows.append(f"控件观察 · {snap.coverage}，{len(snap.controls)} 项中有 {count} 项可读状态或输入线索。"
                + ("已共享画面，可辅助定位。" if snap.image else "未共享画面。"))
    if snap.coverage != "可见范围":
        rows.append("控件可能遗漏，不能推断目标唯一。")
    if not snap.activity or snap.activity.blocks(snap.hwnd, snap.created) or getattr(info, "yielded", False):
        rows.append("输入状态未知或用户正在操作，暂缓写入。")
    if getattr(info, "project", ()):
        rows.append("工程观察 · " + notes(snap).purpose + "可用「整理工程经验」审阅。")
    cfg = owner.cfg
    if isinstance(getattr(cfg, "references", None), list):
        sources_found = references.find(cfg, "", info)
        sources = Counter(token.upper() for note in sources_found for token in set(re.findall(
            r"API|SDK|插件|脚本|教程", note.category + " " + note.name + " " + note.steps, re.I)))
        rows.append(f"本机适用资料 {len(sources_found)} 条" + ("，提到 " + "、".join(sources) + "，仅供查阅。" if sources else "。"))
    if isinstance(getattr(cfg, "skills", None), list):
        skills = library.search(cfg, provider=info.provider)
        rows.append(f"同软件技能 {len(skills)} 项，运行前需预演或按已保存原版复核。")
    return "\n".join(rows)
