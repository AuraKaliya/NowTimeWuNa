"""检索结果是预览。日常自由表达继续走通用会话，只有明确选中的方案才可执行。"""

import re

from nowtime.application.actions.evidence import advice_only
from nowtime.application.skills import library, run
from nowtime.core.observation import DesktopError


def suggest(owner, text, snap):
    """查找名称、说明、软件对象和最近的同类操作，重名、多个可变步骤时交用户选择。"""
    if len(snap.capabilities) != 1:
        return ()
    cap, = snap.capabilities
    cfg, s = owner.cfg, owner.session
    options = list(library.search(cfg, text, cap.provider))
    recent = s.skill_history.steps
    if recent and recent[-1].plugin().name == cap.provider:
        options.append(library.Skill("刚才的操作", (recent[-1],)))
    for i, item in enumerate(s.routines, 1):
        if item.plugin().name == cap.provider:
            options.append(library.Skill(f"常用流程{i}", (item,)))
    if re.search("同款|上次|刚才|照旧", text):
        options.extend(item for item in library.search(cfg, provider=cap.provider) if item not in options)
    return tuple(options)


def handle(owner, text):
    """明确引用历史时只解释或预填。可通过独立的准确技能名运行已保存版本。"""
    s = owner.session
    if (not s or not s.options.autonomous or s.options.native or s.planner or s.options.visual_explore
            or s.source.follow or s.source.monitor or s.source.peers):
        return False
    clean = text.strip().rstrip("。！!")
    explicit = re.fullmatch(r"(?:执行|运行|使用)技能[ ：:]*「?([^「」]+)」?", clean)
    recall = re.search(r"同款|照上次|按上次|像上次|和上次一样|再做一个一样的", clean)
    lookup = re.fullmatch(r"(?:查找|查|搜索|预览|查看)技能[ ：:]*(.*)", clean)
    if not (explicit or recall or lookup):
        return False
    if not (getattr(owner.cfg, "skills", None) or s.routines or s.skill_history.steps or explicit or lookup):
        return False
    if owner.busy or owner.working or owner.pending:
        owner.hold()
    try:
        snap = run.current(owner)
        query = (lookup or explicit)[1] if lookup or explicit else text
        if explicit and not advice_only(text):
            exact = [entry for entry in library.entries(owner.cfg) if entry.name == query]
            if len(exact) == 1:
                item, = exact
                cap = item.match(snap)
                if item.origin != "操作":
                    owner.open_skills((item, item, text))
                    return True
                owner.panel.add(text, "user")
                run.start(owner, item, cap, text)
                return True
        options = suggest(owner, query, snap)
        if not options:
            if recall and not explicit and not lookup:
                return False
            raise DesktopError("没有找到适用于当前软件的技能。可在任务菜单中查看技能库。")
        chosen = options[0]
        revised = chosen
        changes = ""
        for step in chosen.steps:
            extract = getattr(step.plugin(), "suggest_parameters", None)
            if extract and step.values:
                changes = extract(text)
                break
        if changes:
            from dataclasses import replace
            revised = replace(chosen.adjust(snap, changes), origin="编辑")
        if advice_only(text) or lookup or re.search("先别|先不|不用|取消|不要|修改原|改原|改刚才|不建", text):
            owner.panel.add("仅供参考 · " + revised.name + "\n" + revised.description(), "hint")
        else:
            owner.open_skills((chosen, revised, text))
    except DesktopError as exc:
        owner.panel.add(str(exc), "hint")
    return True
