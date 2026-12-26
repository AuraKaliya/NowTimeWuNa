"""在一个已授权的普通窗口内，按当前 UIA 语义生成可逐步探索的操作。"""

from collections import Counter
from dataclasses import dataclass
import re
from time import monotonic

from nowtime.adapters.apps.browser import controls as browser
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
_BROWSING = re.compile(r"寻找|查找|查询|查阅|找到|逐层|浏览|探索|查看|检索|读取|访问|看看|打开|切换|展开|选中|点击")
_EXPLAIN = re.compile(r"教我|演示步骤|说明如何|如何|怎么|怎样|能否|能不能|不要|禁止|不许|别动|请勿|不必|无需|不需要|仅讲解|只讲解|仅解释|只解释")
_WRITE = re.compile(r"(?:请|帮我|再|然后|接着|并且|并|最后|随后|先)*(?:(取消勾选|勾选)[「“]?([\w ·-]{1,40})[」”]?"
                    r"|在[「“]?([\w ·-]{1,40}?)[」”]?(?:中|里)(?:输入|填写|写入)(?:「([^」]+)」|“([^”]+)”))")
_CHANGED = "目标控件、窗口或授权条件已改变，已停止本次探索。"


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


@dataclass(frozen=True)
class _Option:
    """本机保留动作和原始参数，模型仅能选择菜单中的当次编号。"""

    label: str
    action: dict

    @property
    def value(self):
        """只有用户明确指定的输入框允许传入非空文本。"""
        return self.action.get("text", "")


def _navigation(node, words):
    """允许查找指令逐层进入索引，具体按钮必须与用户点名的对象对应。"""
    role, name = node.role, node.name
    if not _BROWSING.search(words) or _EXPLAIN.search(words):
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
    actual = uia.find(api.ElementFromHandle(snap.hwnd), api, snap, node, stop)
    provider = uia.pattern(actual, "Value")
    if not provider or provider.CurrentIsReadOnly:
        return "不可写"
    current = provider.CurrentValue
    return "空白" if current == "" else "已核实填写" if current == expected else "已有内容"


class DesktopSurface:
    """一条定稿、一扇获准客户窗。重新观察前禁止再次使用已经发出的提议。"""

    def __init__(self, snapshot, words, *, limit=20):
        """初始授权仅绑定单窗，不把组合坐标或专业插件对象当普通控件。"""
        if (type(snapshot) is not Snapshot or not snapshot.hwnd or not 1 <= limit <= 64
                or snapshot.capabilities or not words or d._SECRET.search(words)):
            raise DesktopError("请选择一个具备普通可访问控件的非敏感窗口。")
        self.hwnd, self.pid, self.title = snapshot.hwnd, snapshot.pid, snapshot.title
        self._owner = window_tree.process(self.pid)
        self._root = d.foreground_root(self.hwnd)
        self._limit = limit
        self._requests = _requests(words)
        self._words = re.sub(r"(?:输入|填写|写入)(?:「[^」]*」|“[^”]*”)", "", words)
        self._generation = 0
        self._state = None
        self._menu = {}
        self._written = {}
        self._spent = set()
        self._verified = False
        self.validate()

    def validate(self):
        """校验进程出生时间、前台归属与物理宿主，拒绝绕过协作浏览器和文件接口。"""
        pid, title = d._target(self.hwnd)
        if (pid != self.pid or not d.same_title(title, self.title)
                or window_tree.process(pid) != self._owner or d.foreground_root(self.hwnd) != self._root
                or browser.is_browser(self) or explorer.explorer(self)
                or self._owner[1].casefold() in {"firefox", "iexplore", "chrome", "msedge", "explorer"}):
            raise DesktopError(_CHANGED)
        input_focus.require_background(self._root)

    def _project(self, api, snap, stop):
        """构造受限读数和可用动作。隐藏句柄、进程、运行时标识、坐标及输入框原值。"""
        if len(snap.controls) >= 128:
            raise DesktopError("可见控件太多，无法排除同名目标，请缩小共享范围。")
        counts = Counter(n.name for n in snap.controls if n.role != 50020)
        rows, menu, satisfied = [], [], set()
        requested = {(role, name): value for role, name, value in self._requests}
        for index, node in enumerate(snap.controls, 1):
            role, name = node.role, node.name
            if role not in _ROLES or _unsafe(name) or node.blocked:
                continue
            row = {"角色": _ROLES[role], "名称": name}
            rows.append(row)
            for field, label in (("selected", "已选中"), ("checked", "已勾选"),
                                 ("expanded", "已展开"), ("range_value", "数值")):
                value = getattr(node, field)
                if value is not None:
                    row[label] = value
            if not node.enabled:
                row["不可用"] = True
            if not node.enabled or not node.runtime_id or counts[name] != 1:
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
                    elif name.startswith(("显示", "隐藏", "自动换行")) or d.auto_allowed(snap, {"type": "click", "id": index}):
                        menu.append(_Option(("勾选" if wanted else "取消勾选") + name,
                                            {"type": "set_checked", "id": index, "checked": wanted}))
                continue
            nav = _navigation(node, self._words)
            if nav:
                menu.append(_Option(f"{nav[0]}{_ROLES[role]}「{name}」", {"type": nav[1], "id": index}))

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
        return {"控件": rows}, tuple(approved[:self._limit])

    def _read(self, stop=None):
        """只对可丢弃的过期采样短时重读，不能据此重放操作。"""
        self._verified = False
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
        snap, state, options = self._read()
        stamp = (snap.title, snap.rect, snap.controls, state, options)
        if stamp != self._state:
            self._generation += 1
        self._state = stamp
        self._menu = {f"ui-{self._generation}-{i}": item for i, item in enumerate(options, 1)}
        return {**state, "actions": [{"id": key, "label": item.label} for key, item in self._menu.items()]}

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

    def perform(self, key, value, stop):
        """提交前整窗重绑，提交后独立观察。只调用一次既有后台执行器。"""
        d._checkpoint(stop)
        self.authorize(key, value)
        action = self._menu[key].action
        self._menu.clear()
        snap, before, options = self._read(stop)
        if (snap.title, snap.rect, snap.controls, before, options) != self._state:
            raise DesktopError(_CHANGED)
        node, kind = snap.controls[action["id"] - 1], action["type"]
        self._spent.add((node.runtime_id, kind))
        d._checkpoint(stop)
        background.execute(snap, action, stop)
        if kind in ("type", "set_checked"):
            self._written[node.role, node.name] = node.runtime_id
        # Invoke 可以异步切页。位置或临时编号变化不足以证明页面确实已切换。
        deadline = monotonic() + 1.5
        while True:
            d._checkpoint(stop, .045)
            current, after, _ = self._read(stop)
            if kind in ("type", "set_checked"):
                return  # _project 已验证已写入对象和值。
            if kind == "click" and before != after:
                return
            if kind in ("select", "expand") and any(
                    (n.role, n.runtime_id, n.name) == (node.role, node.runtime_id, node.name)
                    and (n.selected if kind == "select" else n.expanded) is True for n in current.controls):
                return
            if monotonic() >= deadline:
                raise DesktopError("未核实操作后的界面变化，已保留现场，不会重复操作。")
