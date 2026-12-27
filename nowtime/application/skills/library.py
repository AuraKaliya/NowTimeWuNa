"""软件技能只含经过校验的命令和参数。运行时事实、窗口、原话和授权都留在会话内。"""

from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import re
import unicodedata

from nowtime.application import routines
from nowtime.application.skills import controls, review
from nowtime.application.skills.options import Display, restore as restore_display
from nowtime.application.ports import settings
from nowtime.core.observation import DesktopError

ORIGINS = ("操作", "示范", "编辑", "组合")
LIMIT = 32
STEPS = 8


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


def normalize(text):
    """开放名称和表达，忽略全半角、空格及标点。"""
    return "".join(v for v in unicodedata.normalize("NFKC", text).casefold() if v.isalnum())


def similarity(text, name, extra=""):
    """名称精确引用优先，连续短语重叠只产生查找线索。"""
    q, n, rich = map(normalize, (text, name, extra))
    if not q or not n:
        return 0
    if n == q:
        return 4
    if n in q:
        return 3
    if q in n or q in rich:
        return 2
    tokens = {q[i:i+2] for i in range(len(q)-1)}
    matches = sum(t in n or t in rich for t in tokens)
    return (matches / max(1, len(tokens)) + SequenceMatcher(None, q, n).ratio() * .2) if matches else 0


@dataclass(frozen=True)
class Skill:
    """同名修订只更新当前方案，执行中的快照不可被替换。"""

    name: str
    steps: tuple
    origin: str = "操作"
    revision: int = 1

    @property
    def provider(self):
        return self.steps[0].provider if self.generic else self.steps[0].plugin().name

    @property
    def generic(self):
        return isinstance(self.steps[0], controls.Setting)

    @property
    def display(self):
        return isinstance(self.steps[0], Display)

    def export(self):
        return dict(name=self.name, steps=[s.export() for s in self.steps],
                    origin=self.origin, revision=self.revision)

    def description(self):
        """展示真实数值和使用条件，明确新增和修改原件的差别。"""
        items = [f"{i}. {step.describe()}" for i, step in enumerate(self.steps, 1)]
        if self.generic:
            items.append(self.provider + " · 同一安装与版本，重新核对同名控件，跳过已满足项。")
        if self.steps[0].scale is not None:
            items.append(f"尺寸为场景内部单位，每单位 {self.steps[0].scale:g} 米。")
        return "\n".join(items)

    def match(self, snap, *, available=True):
        """预演、参数调整和每步执行都使用同一版本、单位和插件许可。"""
        if self.generic:
            return controls.bind(self.steps, snap)
        caps = [c for c in snap.capabilities if c.provider == self.provider]
        if len(caps) != 1 or any(not step.matches(caps[0]) for step in self.steps):
            raise DesktopError("软件、插件版本、场景单位或能力不匹配，未运行技能。")
        cap = caps[0]
        if self.display:
            from nowtime.application.actions.worklist import Checkbox
            if cap.paused or cap.yielded or not snap.activity or not snap.activity.known or snap.activity.occupied:
                raise DesktopError("请核对独立页面的授权和后台状态。")
            for step in self.steps:
                Checkbox.locate(snap, step.label)
            return cap
        if available and (cap.paused or cap.yielded or any(
                step.command not in cap.available(snap.activity) for step in self.steps)):
            raise DesktopError("请先核对授权、后台状态与当前对象。")
        return cap

    def retarget(self, snap, index, label):
        """用户在草案里选择本轮可读的同类型目标。既有目标和历史不随之更新。"""
        if not self.generic or type(index) is not int or not 0 <= index < len(self.steps):
            raise DesktopError("请先选择通用示范中的一个步骤。")
        steps = list(self.steps)
        steps[index] = replace(steps[index], label=label)
        controls.bind((steps[index],), snap)
        return decode(replace(self, steps=tuple(steps), origin="编辑").export())

    def adjust(self, snap, changes, index=None):
        """只改本次明确选中的步骤，原模板保持不变。"""
        if not changes.strip():
            return self
        cap = self.match(snap, available=False)
        choices = [i for i, step in enumerate(self.steps) if step.values]
        if index is None and len(choices) != 1:
            raise DesktopError("请在技能库中选择要修改的具体步骤。")
        key = choices[0] if index is None else index
        if key not in choices:
            raise DesktopError("当前步骤没有可调参数。")
        steps = list(self.steps)
        old = steps[key]
        if self.generic:
            steps[key] = old.adjust(changes)
            return replace(self, steps=tuple(steps))
        revise = getattr(old.plugin(), "revise", None)
        if not revise:
            raise DesktopError("当前插件不支持更改参数。")
        values = revise(old.action, cap, changes)
        steps[key] = replace(old, values=tuple(values.items()))
        changed = replace(self, steps=tuple(steps))
        decode(replace(changed, name=self.name or "临时草案").export())
        return changed


def decode(entry):
    """逐步复用受限参数协议，不允许来自存档的未知字段、混用范围或可执行脚本。"""
    if not isinstance(entry, dict) or set(entry) != {"name", "steps", "origin", "revision"}:
        raise DesktopError("技能格式无效。")
    name, items, revision = entry["name"], entry["steps"], entry["revision"]
    if (not isinstance(name, str) or not normalize(name) or name != name.strip() or len(name) > 40
            or any(unicodedata.category(c).startswith("C") or c in '<>\\/|:「」' for c in name)
            or not isinstance(items, list) or not 1 <= len(items) <= STEPS
            or entry["origin"] not in ORIGINS or type(revision) is not int or not 1 <= revision <= 999999):
        raise DesktopError("请用 1 至 40 个字符命名，最多八步，不使用路径或控制字符。")
    steps = []
    for raw in items:
        if isinstance(raw, dict):
            current = (controls.restore(raw) if "kind" in raw else restore_display(raw),)
        else:
            current = routines.restore([raw])
        if not current or current[0].export() != raw:
            raise DesktopError("步骤或参数不受当前插件支持，请重新核对。")
        item, = current
        if steps:
            head = steps[0]
            if type(head) is not type(item) or head.version != item.version or head.scale != item.scale:
                raise DesktopError("单个技能只能在同一软件版本和场景单位下使用。")
            if (head.source != item.source if isinstance(head, controls.Setting)
                    else head.plugin() is not item.plugin()):
                raise DesktopError("不能混用不同软件的步骤。")
        if isinstance(item, (Display, controls.Setting)):
            if entry["origin"] == "操作" or any(x.label == item.label for x in steps):
                raise DesktopError("示范中的目标有重复或来源不符。")
        steps.append(item)
    return Skill(name, tuple(steps), entry["origin"], revision)


def entries(cfg):
    """失效记录不参与检索，保存其它项目时原样保留，避免静默覆盖。"""
    for entry in cfg.skills[:LIMIT]:
        try:
            yield decode(entry)
        except (DesktopError, TypeError, ValueError, KeyError, OverflowError):
            continue


def combine(first, second):
    """内联已核实的步骤，保持原始顺序。修改源技能不会改变已审阅的组合。"""
    if not first or not second:
        raise DesktopError("先选择两项技能。")
    draft = Skill("组合草案", first.steps + second.steps, "组合")
    return decode(draft.export())


def mentioned(cfg, snap, words):
    """收音中只预查点名的一项，不读教程、不执行、不把候选存入后续计划。"""
    phrase = normalize(words)
    hits = []
    for entry in cfg.skills[:LIMIT]:
        if isinstance(entry, dict) and isinstance(name := entry.get("name"), str) and 2 <= len(name) <= 40:
            token = normalize(name)
            if len(token) >= 2 and token in phrase:
                hits.append(entry)
    if len(hits) != 1:
        return ""
    try:
        skill = decode(hits[0])
        if skill.provider != subject(snap).provider:
            return ""
        skill.match(snap)
    except (DesktopError, ValueError, OverflowError, KeyError, TypeError):
        return ""
    return f"候选「{skill.name}」 · {len(skill.steps)} 步 · 待定稿"


def rank(item, text):
    """由专业模块提供候选的适用性线索。名称引用优先，不以检索结果授权动作。"""
    if not text:
        return 1
    literal = similarity(text, item.name, item.description())
    if literal >= 3 or item.generic or item.display:
        return literal
    plugin = item.steps[0].plugin()
    evaluate = getattr(plugin, "relevance", None)
    weight = evaluate(item.steps, text) if evaluate else 0
    if weight is None:
        return 0
    return min(2.9, literal + .85 * weight) if literal else 0


def search(cfg, text="", provider=None):
    """有查询时按匹配度和稳定的名称排序，库总览保留保存顺序。"""
    ranked = []
    for item in entries(cfg):
        if provider and item.provider != provider:
            continue
        score = rank(item, text)
        if score:
            ranked.append((score, item))
    if text:
        ranked.sort(key=lambda pair: (-pair[0], normalize(pair[1].name)))
    return tuple(item for _, item in ranked)


def versions(cfg, skill):
    """旧版每次取出重新校验，失效插件不能通过回退复活。"""
    seen = set()
    for data in review.prior(cfg, skill):
        try:
            item = decode(data)
        except (DesktopError, ValueError, OverflowError, KeyError, TypeError):
            continue
        if item.revision < skill.revision and item.revision not in seen and item.provider == skill.provider:
            seen.add(item.revision)
            yield item


def rollback(cfg, skill, earlier):
    """回退先形成草案，需用户比较后再更新为递增的新版本。"""
    if earlier not in versions(cfg, skill) or cfg.skills.count(skill.export()) != 1:
        raise DesktopError("请选择同一技能的有效历史版本。")
    return replace(earlier, name=skill.name, origin="编辑", revision=skill.revision)


def change(owner, before, after):
    """检查旧版本和名称冲突，写盘成功后才切换当前状态。"""
    cfg = owner.cfg
    items = list(cfg.skills)
    if before is not None:
        if items.count(before.export()) != 1:
            raise DesktopError("技能已变更，请重新打开技能库。")
        items.remove(before.export())
    if after is not None:
        after = decode(replace(after, revision=before.revision + 1 if before else 1).export())
        if before and before.provider != after.provider:
            raise DesktopError("请为不同软件的技能另取名称。")
        if len(items) >= LIMIT:
            raise DesktopError("技能库已满，请先删除不用的方案。")
        if any(isinstance(k, dict) and isinstance(k.get("name"), str)
               and normalize(k["name"]) == normalize(after.name) for k in items):
            raise DesktopError("名称已存在。请另取名称或选择原技能后明确更新。")
        items.insert(0, after.export())
    versions_, results = review.revise(cfg, before, after)
    try:
        settings.save(replace(cfg, skills=items, skill_versions=versions_, skill_results=results), owner.prefs_path)
    except OSError as exc:
        raise DesktopError("无法保存技能，仍使用原设置。") from exc
    cfg.skills, cfg.skill_versions, cfg.skill_results = items, versions_, results
    return after


class History:
    """本次共享的连续成功步骤，用户在界面上选择要保存的末尾几步。"""

    def __init__(self):
        self.clear()

    def clear(self):
        """中断的提交不得跨过空缺与下一次成功拼接。"""
        self.steps = ()
        self.binding = None

    def record(self, plan, result):
        """中间混入不支持的动作、失败或换源时不拼接。"""
        item = routines.verified(plan, result)
        if not item:
            self.clear()
            return None
        cap, = [c for c in plan.snapshot.capabilities if item.command in c.commands]
        key = cap.provider, cap.identity, cap.version, cap.unit_scale
        self.steps = ((self.steps if self.binding == key else ()) + (item,))[-STEPS:]
        self.binding = key
        return item
