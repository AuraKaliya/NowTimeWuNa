"""在一个已授权的普通窗口内，按当前 UIA 语义生成可逐步探索的操作。"""

from collections import Counter
from dataclasses import dataclass
import json
import re
from time import monotonic

from nowtime.adapters.apps.explorer import controls as explorer
from nowtime.adapters.windows import background, controls as uia, foreground as d, input_focus, window_tree
from nowtime.core.observation import DesktopError, FrameMoved, Snapshot


_ROLES = {50000: "按钮", 50002: "复选框", 50004: "编辑框", 50007: "列表项", 50008: "列表",
          50013: "单选项", 50015: "滑块", 50016: "微调框", 50017: "状态", 50019: "选项卡",
          50020: "文本", 50023: "树", 50024: "树节点", 50026: "分组", 50029: "数据项",
          50034: "标题", 50035: "列名"}
_DANGER = re.compile(
    r"安装|下载|启动|导出|导入|保存|同步|应用更改|注销|关机|重启|覆盖|复制|剪切|粘贴|新建|添加|"
    r"写入|修改|更改|撤销|清理|取消|退出|关闭|交易|支付|验证|权限|隐私|账户|账号|远程|脚本|"
    r"打印|替换|更新|撤回|创建|重命名|改名|恢复|重试|激活|禁用|启用|移动|转移|绑定|切断|记录宏|"
    r"\b(save|apply|install|download|export|import|start|launch|paste|cut|copy|change|edit|new|"
    r"grant|sync|update|cancel|exit|shutdown|record|connect|write|create|add|overwrite|print)\b", re.I)
_INDEX = re.compile(r"[\w ·-]{0,18}(?:目录|分类|栏目|列表|详情|概览|索引|导航|面板|选项卡|视图|资料库|"
                    r"上一页|下一页|返回|首页|catalog|categories|overview|details|list|home|back)", re.I)
_BROWSING = re.compile(r"(?:^|[，。；,\s])(?:查|搜)(?=\S)|寻找|查找|查询|查阅|找到|逐层|浏览|探索|查看|检索|读取|访问|看看|打开|切换|展开|选中|点击")
_EXPLAIN = re.compile(r"教我|演示步骤|说明如何|如何|怎么|怎样|能否|能不能|不要|禁止|不许|别动|请勿|不必|无需|不需要|仅讲解|只讲解|仅解释|只解释")
_WRITE = re.compile(r"(?:请|帮我|再|然后|接着|并且|并|最后|随后|先)*(?:(取消勾选|勾选)[「“]?([\w ·-]{1,40})[」”]?"
                    r"|在[「“]?([\w ·-]{1,40}?)[」”]?(?:中|里)(?:输入|填写|写入)(?:「([^」]+)」|“([^”]+)”))")
_CHANGED = "目标控件、窗口或授权条件已改变，已停止本次探索。"
_UNCERTAIN = "未核实写入目标和其它控件状态，结果待核实。已保留现场，不会重发。"


def _unsafe(name):
    """除后台通用保护外，未知应用还排除容易触发跨窗口、持久写入的操作。"""
    return (not name or len(name) >= 96 or any(rule.search(name) for rule in
            (d._SECRET, d._RISK, uia.HIGH_IMPACT, _DANGER, d._FORBIDDEN_TEXT)))


def _clauses(words):
    """仅将引号外的标点解释为分句，防止把用户引用的数据当成下一条授权。"""
    pairs = {"「": "」", "“": "”", "‘": "’", "『": "』", '"': '"'}
    start, quote = 0, None
    for i, ch in enumerate(words):
        if quote and ch == quote:
            quote = None
        elif ch in pairs or ch in pairs.values():
            if quote or ch not in pairs:
                raise DesktopError("请检查输入文字的引号。")
            quote = pairs[ch]
        elif not quote and ch in "，,。；;！!":
            yield words[start:i].strip()
            start = i + 1
    if quote:
        raise DesktopError("请检查输入文字的引号。")
    yield words[start:].strip()


def _requests(words):
    """仅从独立的用户原话子句提取写权限，界面显示的文字不能成为输入或授权。"""
    result = []
    if _EXPLAIN.search(words):
        return ()
    for clause in _clauses(words):
        match = _WRITE.fullmatch(clause)
        if not match:
            continue
        verb, checkbox, edit, curved, quoted = match.groups()
        if checkbox:
            result.append((50002, checkbox.strip(), verb == "勾选"))
        else:
            result.append((50004, edit.strip(), curved or quoted))
    if len({r[:2] for r in result}) != len(result):
        raise DesktopError("同一控件有多个写入要求，请分开处理。")
    return tuple(result)


def _semantic_scope(intent, words):
    """上层核验原文和写入顺序。这里只绑定本轮授权和 Windows 可核实的控件类型。"""
    from nowtime.application.actions.control_intent import Scope

    if type(intent) is not Scope or intent.words != words:
        raise DesktopError("尚未核实当前窗口的操作范围。")
    requests = []
    for kind, name, value in intent.writes:
        if not _unsafe(name):
            if kind == "edit" and type(value) is str and not (
                    d._SECRET.search(value) or d._FORBIDDEN_TEXT.search(value.lstrip())):
                requests.append((50004, name, value))
                continue
            if kind == "toggle" and type(value) is bool:
                requests.append((50002, name, value))
                continue
        raise DesktopError("该控件或内容不支持后台写入。")
    return tuple(requests), intent.labels, intent.navigate


@dataclass(frozen=True)
class _Option:
    """本机保留动作和原始参数，模型仅能选择菜单中的当次编号。"""

    label: str
    action: dict

    @property
    def value(self):
        """只有用户明确指定的输入框允许传入非空文本。"""
        return self.action.get("text", "")


def _navigation(node, words, navigate):
    """允许查找指令逐层进入索引，具体按钮必须与用户点名的对象对应。"""
    role, name = node.role, node.name
    if not navigate:
        return None
    named = len(name) >= 2 and name in words
    if role == 50000 and (named or _INDEX.fullmatch(name)):
        return "查看", "click"
    if role == 50024 and node.expanded is False:
        return "展开", "expand"
    if node.selected is False and (role == 50019 or role in (50007, 50024, 50029) and named):
        return "选中", "select"
    return None


def _edit_state(api, snap, node, expected, stop):
    """只在本机比较空值和预期值，不向规划器透露已存在的编辑框内容。"""
    actual = uia.find(api.ElementFromHandle(snap.hwnd), api, snap, node, stop, reading=True)
    provider = uia.pattern(actual, "Value")
    if not provider or provider.CurrentIsReadOnly:
        return "不可写"
    current = provider.CurrentValue
    return "空白" if current == "" else "已核实填写" if current == expected else "已有内容"


def _readable_states(snap, rows, action=None):
    """按完整窗口的运行时身份核对可读状态。预期只改本步目标，不读取额外编辑框的正文。"""
    counts = Counter(node.runtime_id for node in snap.controls)
    states = {}
    for index, node in enumerate(snap.controls, 1):
        edit = rows.get(index, {}).get("内容状态")
        checked = node.checked
        if action and index == action["id"]:
            if action["type"] == "set_checked":
                checked = action["checked"]
            else:
                edit = "已核实填写"
        values = (checked, node.selected, node.expanded, node.range_value, edit)
        if all(v is None for v in values):
            continue
        if not node.runtime_id or counts[node.runtime_id] != 1:
            raise DesktopError("可读控件的身份不唯一，无法核实本步影响。")
        states[node.runtime_id] = (node.role, node.name, node.enabled, node.blocked, values)
    return states


def _pages(rows, options, words, limit):
    """同帧关联行与动作，按可读条数、菜单容量和 UTF-8 大小切页，保留每个本地编号。"""
    by_id = {o.action["id"]: o for o in options}

    def divide(indices):
        """任何动作都随对应行展示，另为上、下页预留菜单位置。"""
        page, choices, used = [], [], 0
        for index in indices:
            row, option = rows[index], by_id.get(index)
            size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if option:
                size += 30 + len(option.label.encode("utf-8"))
            if page and (len(page) >= d.SUMMARY_LIMIT or used + size > 10500
                         or option and len(choices) >= max(1, limit - 2)):
                yield page, choices
                page, choices, used = [], [], 0
            page.append(row)
            used += size
            if option:
                choices.append(option)
        if page:
            yield page, choices

    pages = list(divide(rows))
    if len(pages) == 1:
        return pages
    # 用户点名、与原话有连续片段重叠的项排在前面。排序不能创建许可，未入首页仍能读取。
    terms = {words[i:i+2].casefold() for i in range(len(words)-1)}
    query = words.casefold()

    def rank(index):
        """只有本轮明确请求的写入和文本相关度可改变排序，不改现场与执行编号。"""
        name = rows[index]["名称"].casefold()
        item = by_id.get(index)
        write = item is not None and item.action["type"] in ("type", "set_checked")
        score = sum(name[i:i+2] in terms for i in range(len(name)-1))
        return write, name in query, score

    return list(divide(sorted(rows, key=rank, reverse=True)))


class DesktopSurface:
    """一条定稿、一扇获准客户窗。重新观察前禁止再次使用已经发出的提议。"""

    def __init__(self, snapshot, words, *, limit=20, stop=None, intent=None):
        """初始授权仅绑定单窗，不把组合坐标或专业插件对象当普通控件。"""
        if (type(snapshot) is not Snapshot or not snapshot.hwnd or not 1 <= limit <= 64
                or snapshot.capabilities or not words or d._SECRET.search(words)):
            raise DesktopError("请选择一个具备普通可访问控件的非敏感窗口。")
        self.hwnd, self.pid, self.title = snapshot.hwnd, snapshot.pid, snapshot.title
        self._owner = window_tree.process(self.pid)
        self._root = d.foreground_root(self.hwnd)
        self._limit = limit
        self._stop = stop
        self._semantic = intent is not None
        if self._semantic:
            self._requests, self._words, self._navigate = _semantic_scope(intent, words)
        else:
            # 旧的多窗调用方仍使用原来的窄许可。语义校验失败绝不退回旧路径。
            self._requests = _requests(words)
            self._words = re.sub(r"(?:输入|填写|写入)(?:「[^」]*」|“[^”]*”)", "", words)
            self._navigate = bool(_BROWSING.search(self._words) and not _EXPLAIN.search(self._words))
        self._generation = 0
        self._state = None
        self._view = None
        self._seen = {}
        self._page = 0
        self._paging = False
        self._menu = {}
        self._written = {}
        self._spent = set()
        self._verified = False
        self._expected = None
        self._uncertain = False
        self.validate()

    def validate(self):
        """校验进程出生时间、前台归属与物理宿主，拒绝对浏览器和文件夹使用通用后台控制。"""
        pid, title = d._target(self.hwnd)
        if (pid != self.pid or not d.same_title(title, self.title)
                or window_tree.process(pid) != self._owner or d.foreground_root(self.hwnd) != self._root
                or d.is_browser(self) or explorer.explorer(self)
                or self._owner[1].casefold() in {"firefox", "iexplore", "chrome", "msedge", "explorer"}):
            raise DesktopError(_CHANGED)
        input_focus.observe_route(self._root, self._stop)

    def _project(self, api, snap, stop):
        """构造受限读数和可用动作。隐藏句柄、进程、运行时标识、坐标及输入框原值。"""
        counts = Counter(n.name.casefold() for n in snap.controls if n.role != 50020)
        rows, menu, satisfied = {}, [], set()
        requested = {(role, name): value for role, name, value in self._requests}
        for index, node in enumerate(snap.controls, 1):
            role, name = node.role, node.name
            if role not in _ROLES or _unsafe(name) or node.blocked:
                continue
            row = {"角色": _ROLES[role], "名称": name}
            rows[index] = row
            for field, label in (("selected", "已选中"), ("checked", "已勾选"),
                                 ("expanded", "已展开"), ("range_value", "数值")):
                value = getattr(node, field)
                if value is not None:
                    row[label] = value
            if not node.enabled:
                row["不可用"] = True
            if counts[name.casefold()] > 1 and role != 50020:
                if name in self._words and len(name) >= 2:
                    raise DesktopError("可见区域含同名目标，请先区分它们。")
                continue
            if not node.enabled or not node.runtime_id:
                continue
            identity = (role, name)
            if identity in requested:
                wanted = requested[identity]
                if role == 50004:
                    edit = row["内容状态"] = _edit_state(api, snap, node, wanted, stop)
                    if edit == "已核实填写":
                        satisfied.add(identity)
                    elif edit == "空白":
                        menu.append(_Option(f"在「{name}」中输入原话指定文字（value）",
                                            {"type": "type", "id": index, "text": wanted}))
                elif type(node.checked) is bool:
                    if node.checked == wanted:
                        satisfied.add(identity)
                    elif (self._semantic or name.startswith(("显示", "隐藏", "自动换行"))
                          or d.auto_allowed(snap, {"type": "click", "id": index})):
                        menu.append(_Option(("勾选" if wanted else "取消勾选") + name,
                                            {"type": "set_checked", "id": index, "checked": wanted}))
                continue
            nav = _navigation(node, self._words, self._navigate)
            if nav:
                menu.append(_Option(f"{nav[0]}{_ROLES[role]}「{name}」", {"type": nav[1], "id": index}))

        if self._expected is not None and _readable_states(snap, rows) != self._expected:
            raise DesktopError(_UNCERTAIN)
        for identity, rid in self._written.items():
            if identity not in satisfied or not any(n.runtime_id == rid and (n.role, n.name) == identity
                                                    for n in snap.controls):
                raise DesktopError("已处理的控件被改动或替换，已保留现场。")
        pending = next((pair for pair in requested if pair not in satisfied), None)
        approved = []
        for option in menu:
            n = snap.controls[option.action["id"] - 1]
            if option.action["type"] in ("type", "set_checked") and pending != (n.role, n.name):
                continue
            if (n.runtime_id, option.action["type"]) in self._spent:
                continue
            d.describe(snap, option.action)
            approved.append(option)
        if not rows:
            raise DesktopError("此窗口未提供可核实的可访问控件，请选择其他区域。")
        self._verified = pending is None
        return rows, tuple(approved)

    def _read(self, stop=None):
        """写入后的任一有效读数有反证即停止，后续恢复原状也不能抹掉已经观察到的影响。"""
        self._verified = False
        if self._uncertain:
            raise DesktopError(_UNCERTAIN)
        try:
            return self._sample(stop)
        except Exception:
            self._verified = False
            self._uncertain = self._expected is not None
            raise

    def _sample(self, stop):
        """只对可丢弃的过期采样短时重读，不能据此重放操作。"""
        self.validate()
        with d._session() as api:
            for attempt in range(3):
                try:
                    snap = d._observe(api, self.hwnd, False, expected=self, stop=stop, strict_text=True)
                    break
                except FrameMoved:
                    if attempt == 2:
                        raise
                    d._checkpoint(stop, .035)
            state, options = self._project(api, snap, stop)
        self.validate()
        return snap, state, options

    def observe(self):
        """同名同位置但运行时身份变化也会令原选择作废，模型看不到本机绑定详情。"""
        self._menu.clear()
        self._view = None
        paging, self._paging = self._paging, False
        try:
            snap, rows, options = self._read(self._stop)
        except Exception:
            self._state = None
            self._seen.clear()
            raise
        stamp = (snap.title, snap.rect, snap.controls, rows, options)
        if stamp != self._state:
            self._seen.clear()
            self._generation += 1
            self._page = 0
            if paging:
                self._state = None
                raise DesktopError("翻页时控件已改变，请重新观察。")
        self._state = stamp
        pages = _pages(rows, options, self._words, self._limit)
        visible, choices = pages[self._page]
        self._seen[self._page] = tuple(dict(row) for row in visible)
        self._view = {"控件": visible}
        choices = list(choices)
        if len(pages) > 1:
            self._view["覆盖"] = {"范围": "本次可见控件", "全部展示": False, "可展示项": len(rows),
                                "本页项": len(visible), "当前页": self._page+1, "总页数": len(pages),
                                "版本": self._generation}
            for offset, label in ((1, "下一页"), (-1, "上一页")):
                if 0 <= self._page + offset < len(pages):
                    choices.append(_Option("仅查看控件摘要" + label + "（不操作窗口）",
                                           {"type": "inspect_page", "page": self._page + offset}))
        self._menu = {f"ui-{self._generation}-{i}": item for i, item in enumerate(choices, 1)}
        return {**self._view, "actions": [{"id": key, "label": item.label,
                                          "observation": item.action["type"] == "inspect_page"}
                                         for key, item in self._menu.items()]}

    def page_evidence(self, view):
        """只合并同一状态下实际展示过的页，回访不复制证据，不对未查看的行作答。"""
        if self._state is None or self._view is None or self._view != view:
            raise ValueError("当前观察已过期")
        return {"控件": [dict(row) for page in sorted(self._seen) for row in self._seen[page]]}

    def local_evidence(self, view):
        """仅供本机核对同名字段和写入范围，禁止将分页之外的完整数据混入模型上下文。"""
        if self._state is None or self._view is None or self._view != view:
            raise ValueError("当前观察已过期")
        return {"控件": list(self._state[3].values())}

    def reveal_page(self, key, value, stop):
        """仅推进同一观察的本地页号。窗口变化时取消翻页，不建立实际输入或写入记录。"""
        self.authorize(key, value)
        action = self._menu[key].action
        if action["type"] != "inspect_page":
            raise ValueError("需要本页的观察编号")
        d._checkpoint(stop)
        self.validate()
        self._menu.clear()
        self._view = None
        old, self._page = self._page, action["page"]
        self._paging = True
        self._generation += 1
        return old + 1, self._page + 1

    def authorize(self, key, value):
        """菜单以外的提议、附加参数或名称相同的替代文本没有执行许可。"""
        if type(key) is not str or key not in self._menu or type(value) is not str or self._menu[key].value != value:
            raise ValueError("请核对当前菜单与定稿指定文字")

    def is_write(self, key):
        """写许可由当前已绑定的本机动作判断，不能通过可见名称冒充导航。"""
        return self._menu[key].action["type"] in ("type", "set_checked")

    def writes_verified(self):
        """最后一次实际回读需覆盖原话中所有写入子句，不能以模型完成声明替代。"""
        return self._verified

    def requested_writes_satisfied(self):
        """仅有明确写入目标且本次已逐项核实，才可将初始状态视作已满足。"""
        return bool(self._semantic and self._requests and self._verified and self._view is not None)

    def perform(self, key, value, stop):
        """提交前整窗重绑，提交后独立观察。每次执行只选择一条路径。"""
        d._checkpoint(stop)
        self.authorize(key, value)
        action = self._menu[key].action
        if action["type"] == "inspect_page":
            raise ValueError("查看摘要不能派发为操作")
        self._menu.clear()
        # 提交前复查如遇到窗口变化或接管，原页同样不能再作为当前证据。
        stamp = self._state
        self._view = self._state = None
        self._seen.clear()
        snap, before, options = self._read(stop)
        if (snap.title, snap.rect, snap.controls, before, options) != stamp:
            raise DesktopError(_CHANGED)
        node, kind = snap.controls[action["id"] - 1], action["type"]
        writing = kind in ("type", "set_checked")
        expected = _readable_states(snap, before, action) if writing else None
        self._spent.add((node.runtime_id, kind))
        d._checkpoint(stop)
        # 发生实际导航后重新建立新页面的状态基线。
        self._expected = expected
        self._verified = False
        try:
            if getattr(getattr(stop, "options", None), "foreground_control", False) is True:
                from nowtime.adapters.windows.control import perform
                perform(snap, action, stop, navigation=False)
            else:
                background.execute(snap, action, stop)
            if writing:
                self._written[node.role, node.name] = node.runtime_id
                # 对照两次完整回读，也覆盖异步反转的其它开关。下一次操作前仍沿用这个基线。
                for _ in range(2):
                    d._checkpoint(stop, .045)
                    self._read(stop)
                return
        except Exception:
            self._verified = False
            self._uncertain = writing
            raise
        # Invoke 可以异步切页。位置或临时编号变化不足以证明页面确实已切换。
        deadline = monotonic() + 1.5
        while True:
            d._checkpoint(stop, .045)
            current, after, _ = self._read(stop)
            if kind == "click" and list(before.values()) != list(after.values()):
                return
            if kind in ("select", "expand") and any(
                    (n.role, n.runtime_id, n.name) == (node.role, node.runtime_id, node.name)
                    and (n.selected if kind == "select" else n.expanded) is True for n in current.controls):
                return
            if monotonic() >= deadline:
                raise DesktopError("未核实操作后的界面变化，已保留现场，不会重复操作。")
