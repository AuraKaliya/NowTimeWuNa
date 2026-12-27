"""检索结果是预览。日常自由表达继续走通用会话，只有明确选中的方案才可执行。"""

import re

from nowtime.application.actions.evidence import advice_only
from nowtime.application.skills import discovery, library, run
from nowtime.core.observation import DesktopError


def suggest(owner, text, snap):
    """查找名称、说明、软件对象和最近的同类操作，重名、多个可变步骤时交用户选择。"""
    try:
        cap = discovery.subject(snap)
    except DesktopError:
        return ()
    cfg, s = owner.cfg, owner.session
    options = list(library.search(cfg, text, cap.provider))
    if not re.search("同款|上次|刚才|照旧|再做一个一样的", text):
        return tuple(options)
    recent = s.skill_history.steps
    if recent and recent[-1].plugin().name == cap.provider:
        options.append(library.Skill("刚才的操作", (recent[-1],)))
    for i, item in enumerate(s.routines, 1):
        if item.plugin().name == cap.provider:
            options.append(library.Skill(f"常用流程{i}", (item,)))
    options.extend(item for item in library.search(cfg, provider=cap.provider) if item not in options)
    return tuple(item for item in options if item.generic or item.display or
                 not (judge := getattr(item.steps[0].plugin(), "relevance", None)) or judge(item.steps, text) is not None)


def handle(owner, text):
    """明确引用历史时只解释或预填。可通过独立的准确技能名运行已保存版本。"""
    s = owner.session
    if (not s or not s.options.autonomous or s.options.native or s.planner or s.options.visual_explore
            or not s.source or s.source.follow or s.source.monitor or s.source.peers):
        return False
    clean = text.strip().rstrip("。！!")
    explicit = re.fullmatch(r"(?:执行|运行|使用)技能[ ：:]*「?([^「」]+)」?", clean)
    recall = re.search(r"同款|照上次|按上次|像上次|和上次一样|再做一个一样的|照旧", clean)
    lookup = re.fullmatch(r"(?:查找|查|搜索|预览|查看)技能[ ：:]*(.*)", clean)
    if not (explicit or recall or lookup):
        # 引用已命名技能的自然表达只展示建议。未命中时保留普通会话入口。
        if not isinstance(getattr(owner.cfg, "skills", None), list) or not re.search("沿用|复用|套用|照着|按.*再", clean):
            return False
        phrase = library.normalize(clean)
        if not any(len(library.normalize(v.name)) >= 2 and library.normalize(v.name) in phrase
                   for v in library.entries(owner.cfg)):
            return False
        recall = True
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
        score = library.rank(chosen, query)
        if (not lookup and len(options) > 1 and score and score < 3
                and any(other.steps != chosen.steps and library.rank(other, query) == score
                        for other in options[1:])):
            names = "、".join(item.name for item in options[:5])
            owner.panel.add(f"有多个相近方案 · {names}。请在专业技能库中选择，尚未执行。", "hint")
            return True
        revised = chosen
        changes = ""
        for step in (() if chosen.generic else chosen.steps):
            extract = getattr(step.plugin(), "suggest_parameters", None)
            if extract and step.values:
                changes = extract(text)
                break
        if changes:
            from dataclasses import replace
            revised = replace(chosen.adjust(snap, changes), origin="编辑")
        if advice_only(text) or lookup or re.search("先别|先不|不用|取消|不要|修改原|改原|改刚才|不建", text):
            note = "仅供参考 · " + revised.name + "\n" + revised.description()
            if lookup and len(options) > 1:
                note += "\n还找到 · " + "、".join(v.name for v in options[1:5])
            owner.panel.add(note, "hint")
        else:
            owner.open_skills((chosen, revised, text))
    except DesktopError as exc:
        owner.panel.add(str(exc), "hint")
    return True
