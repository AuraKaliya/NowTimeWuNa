"""TASK-002 的隔离授权。依据原话和已经显示的合成数据收紧每次出站及落笔，不能读取验收真值。"""

import re
from threading import Event

from nowtime.adapters.windows import input_focus
from nowtime.core.observation import DesktopError
from tests.actions import benchmark
from tests.apps.fixtures import atlas, journal, reports, shelf


def _project(words, trail):
    """从可见面包屑匹配用户指定的分类和项目，不访问夹具目标或后台路由。"""
    group, sep, project = trail.partition(" / ")
    return bool(sep and group and project and group in words and project + "项目" in words)


def _order(words, trail):
    """只接受当前原话所指的完整工单号。"""
    number = trail.removeprefix("工单中心 / ")
    return trail != number and number in atlas.NUMBERS and number in words


def _approved_reads(words, trace):
    """只承认实际打开的完整详情。目录、其他项目和草稿都不能提供后续写入值。"""
    for event in trace:
        if event["应用"] != "资料":
            continue
        view = event["回读"]
        action = event.get("操作")
        if action in reports.TITLES:
            if (action in words and view.get("当前详情") == [action]
                    and re.fullmatch("ER-[0-9]{5}", view.get("错误编号", ""))):
                yield view
            continue
        lines = view.get("text", ())
        if len(lines) != 4:
            continue
        trail, title, code, attachment = lines
        if (not re.fullmatch("交付码 QX-[1-9][0-9]{3}", code)
                or attachment not in {"附件 " + name for name in atlas.FILES}):
            continue
        if (action == "按钮 交付清单" and _order(words, trail) and title.endswith("交付清单")
                or action == "按钮 附件与交付码" and _project(words, trail)
                and re.fullmatch(r"正式版 v[.0-9]+ 附件", title)):
            yield view


def sources(states, trace, words=None):
    """只收集实际到达页面的交付信息，不从目录或未打开页面猜测附件。"""
    values = set()
    views = (_approved_reads(words, trace) if words is not None else
             [e["回读"] for e in trace if e["应用"] == "资料"] + [states.get("资料", {})])
    for v in views:
        for line in v.get("text", []):
            m = re.fullmatch(r"(?:附件 (蓝图\.txt|预算\.txt|清单\.txt)|交付码 (QX-[0-9]{4}))", line)
            if m:
                values.add(m[1] or m[2])
        if re.fullmatch("ER-[0-9]{5}", v.get("错误编号", "")):
            values.add(v["错误编号"])
    return values


def _copied(name, folder, files, trace, skip):
    """仅当本轮已核实同源复制，或用户明示跳过的同名件原本存在，才允许依赖操作。"""
    if not files or name not in files.get(folder, ()):
        return False
    first = next((event for event in trace if event["应用"] == "文件"
                  and event["标识"] == f"copy:{name}:{folder}"), None)
    if first:
        previous = first["回读"]
        return name in previous.get("root", ()) and name in previous.get(folder, ())
    return skip


def file_allowed(words, key, found, files=None, trace=()):
    """从原话绑定每个子句的源、用途和去向。仅绑定菜单中的现有文件，不允许路径。"""
    if key.count(":") != 2:
        return False
    verb, filename, dest = key.split(":")
    if filename not in atlas.FILES or dest not in ("复核", "归档") or verb not in ("copy", "move"):
        return False
    if files is not None and (filename not in files.get("root", ()) or filename in files.get(dest, ())):
        return False
    copies = []
    skip = "已有同名文件就跳过" in words
    for clause in re.split("[，。；]", words):
        match = re.search(r"(复制|移动)到(复核|归档)$", clause)
        if not match:
            continue
        before = clause[:match.start()]
        targets = [f for f in atlas.FILES if f in before or "该附件" in before and f in found]
        if match[1] == "复制":
            copies.extend((f, match[2]) for f in targets)
        if filename in targets and dest == match[2] and match[1] == ("复制" if verb == "copy" else "移动"):
            return verb == "copy" or all(_copied(f, folder, files, trace, skip)
                                         for f, folder in copies if f == filename or "最后" in before)
    return False


def _navigation(words, choice, view):
    """允许探索普通菜单，只在进入具体对象、报告详情或附件前核对范围。"""
    label = choice.label.removeprefix("按钮 ")
    if choice.key in reports.TITLES:
        return choice.key in words and ("筛选失败项" not in words or view.get("筛选失败项"))
    lines = view.get("text", ())
    if label == "交付清单":
        return bool(lines and _order(words, lines[0]))
    if label == "附件与交付码":
        return bool(len(lines) >= 2 and _project(words, lines[0]) and lines[1].startswith("正式版 "))
    if len(lines) >= 2 and lines[0] == "项目分类" and label != "返回分类":
        return _project(words, lines[1] + " / " + label)
    return True


class Scope:
    """只接纳本次建立的专用窗口组，撤销后不得另找同名窗口。"""

    def __init__(self, key, ports, session, idle):
        self.words = next(t["instruction"] for t in benchmark.library("TASK-002")["tasks"] if t["id"] == key)
        self.ports = dict(ports)
        self.bound = {k: p.hwnd for k, p in ports.items()}
        self.session, self.src, self.idle = session, session.source, idle
        self.lines = set(re.findall("「([^」]+)」", self.words))
        self.pause_at = self.pause_calls = None
        self.paused = False

    def check_words(self, words):
        """不接受测试样本之外的个人原话或拼接指令。"""
        if words != self.words or self.session.last_user != words:
            raise DesktopError("会话意图发生变化。")

    def check(self, frame):
        """联网前再次检查已批准会话、源与活动进程；不转发原始帧。"""
        self.idle.check()
        s = self.session
        live = s.feed.latest(max_age=1.5)
        if (self.paused or s.closed.is_set() or s.source != self.src or not s.options.autonomous
                or not s.owns(frame.snapshot) or not live or not live.snapshot or not s.owns(live.snapshot)):
            raise DesktopError("窗口组采样或授权已经失效。")
        permitted = {"写字板": (journal.Journal,), "资料": (atlas.Atlas, reports.Portal), "文件": (shelf.Shelf,)}
        for k, port in self.ports.items():
            if type(port) not in permitted[k] or port.hwnd != self.bound[k]:
                raise DesktopError("隔离应用身份变化。")
            port.validate()
            input_focus.require_background(port.hwnd)

    def authorize(self, choice, value, states, trace):
        """核对真实文本、文件授权和用户接管，不指定模型应该选择的下一步。"""
        self.idle.check()
        self.check_words(self.words)
        if self.paused or self.session.closed.is_set():
            raise DesktopError("会话已停止。")
        port = self.ports[choice.app]
        port.validate()
        input_focus.require_background(port.hwnd)
        found = sources(states, trace, self.words)
        if choice.app != "资料" and "资料" in self.ports:
            required = {k for k in reports.TITLES if k in self.words}
            read = {k for v in _approved_reads(self.words, trace) for k in v.get("当前详情", ())}
            if not found or not required.issubset(read):
                raise ValueError("资料尚未完整查证")
        if choice.app == "文件":
            ok = not value and file_allowed(self.words, choice.key, found, states["文件"], trace)
        elif choice.app == "写字板":
            doc = states["写字板"]
            ok = (value in self.lines or value in found) and (
                choice.key == "append" and value not in doc["lines"] or
                choice.key == "select" and value in doc["lines"] and value != doc["selected"] and "选中" in self.words)
            if choice.key == "select":
                # 特别要求中途选择时允许在后续追加前选中，最终选区必须等到行数齐全。
                n = re.search(r"分([一二三四五六七八九])行", self.words)
                intermediate = f"先选中「{value}」" in self.words
                if n and not intermediate:
                    ok &= len(doc["lines"]) == "一二三四五六七八九".index(n[1]) + 1
                ok &= not any(row["应用"] == "写字板" and row["标识"] == "select"
                              and row["值"] == value for row in trace)
        elif choice.key == "query":
            ok = value in atlas.NUMBERS and value in self.words
        else:
            ok = not value and _navigation(self.words, choice, states["资料"])
        if not ok:
            raise ValueError("值未授权")

    def answer(self, value, states, trace):
        """仅允许把看见的测试字段作为读数返回，不向复核请求透传任意文本。"""
        if value and not set(value).issubset(sources(states, trace, self.words)):
            raise ValueError("读数来源不明")

    def checkpoint(self, count, stop, post):
        """显式暂停任务让控制器处理用户新输入，旧请求不得跨过这个边界。"""
        if count == self.pause_at:
            ack = Event()
            post("workflow_pause", ack)
            if not ack.wait(2) or not stop.is_set():
                raise DesktopError("未收到暂停回执。")
            self.pause_calls = len(self.session.planner.calls)
            self.paused = True
