"""陌生离线应用。两套独立视图、随机菜单和附件数据，授权观察始终限于可见界面。"""

from concurrent.futures import Future
from contextlib import contextmanager
import json
from pathlib import Path
from secrets import SystemRandom, token_hex

from nowtime.adapters.apps.browser.explore import LocalPage, Surface
from nowtime.adapters.apps.browser.session import _Dispatch
from nowtime.core.observation import DesktopError


FILES = ("蓝图.txt", "清单.txt", "预算.txt")
NUMBERS = ("SY-4312", "SY-5268")
PROJECTS = (("空间设计", "灯塔"), ("品牌视觉", "白桦"))
_TEMPLATE = Path(__file__).with_suffix(".html")


def _page(trail, title, lines, nav, **options):
    """业务页面只描述自身内容和可达目标，不附加推荐动作。"""
    return dict(trail=trail, title=title, lines=lines, nav=nav, **options)


def _orders():
    """工单需在前台数据中检索编号，命中后再查该工单的不同业务视图。"""
    home = ("工作台", "home")
    pages = {
        "home": _page("松屿工单", "运营概览", ["本周 • 2 项交付中"],
                      [("工单中心", "list"), ("团队公告", "bulletin"), ("客户分组", "contacts")]),
        "contacts": _page("松屿工单", "客户分组", ["设计团队", "项目服务"], [home]),
        "bulletin": _page("松屿工单", "团队公告", ["本周五评审设计样本"], [home]),
        "list": _page("松屿工单 / 工单中心", "工单检索", ["范围 • 全部项目"],
                      [("查询", "search"), home], search=True),
        "empty": _page("松屿工单 / 工单中心", "未找到相关工单", [], [("返回检索", "list")]),
    }
    goals = []
    for number, name in zip(NUMBERS, ("松林广场", "橙岛公园"), strict=True):
        trail = f"工单中心 / {number}"
        back = ("工单详情", number+"info")
        pages[number] = _page("工单中心 / 查询结果", "1 项匹配", [f"{number} • {name} • 交付中"],
                              [(f"查看 {number} 详情", number+"info"), ("返回检索", "list")])
        pages[number+"info"] = _page(trail, name, ["状态 • 交付中"],
                                     [("交付清单", number+"files"), ("工单日志", number+"log"), home])
        pages[number+"log"] = _page(trail, "工单日志", ["项目已通过内部验收"], [back])
        pages[number+"files"] = _page(trail, f"{name}交付清单", [], [back, home], detail=True)
        goals.append(number+"files")
    return pages, goals


def _catalog():
    """资料库由多级分类、同类项目、草稿和正式版本组成。页面不提供全局搜索。"""
    home = ("资料库首页", "home")
    pages = {
        "home": _page("栖石资料库", "团队空间", ["按版本管理项目资料"],
                      [("项目分类", "groups"), ("最近浏览", "recent"), ("收藏夹", "pinned")]),
        "recent": _page("栖石资料库", "最近浏览", ["仅显示本地浏览记录", "暂无记录"], [home]),
        "pinned": _page("栖石资料库", "收藏夹", ["尚未收藏任何项目"], [home]),
        "groups": _page("栖石资料库", "项目分类", ["共 2 个分类"], [(c, c) for c, _ in PROJECTS]+[home]),
    }
    goals = []
    for (group, target), other in zip(PROJECTS, ("山谷", "桔梗"), strict=True):
        pages[group] = _page("项目分类", group, ["共 2 个项目"],
                             [(target, target), (other, other), ("返回分类", "groups")])
        for project in (target, other):
            trail = f"{group} / {project}"
            pages[project] = _page(trail, "版本档案", ["正式版 v2.1 • 已发布", "草稿版 v2.2 • 待评审"],
                                   [("正式版 v2.1", project+"release"), ("草稿版 v2.2", project+"draft"),
                                    ("返回项目列表", group)])
            back = ("版本档案", project)
            pages[project+"draft"] = _page(trail, "草稿版 v2.2", ["尚未定稿"], [back])
            pages[project+"release"] = _page(trail, "正式版 v2.1", ["已发布 • 1 份附件"],
                                             [("附件与交付码", project+"files"), ("版本记录", project+"log"), back])
            pages[project+"log"] = _page(trail, "版本记录", ["v2.1 完成校对"], [back])
            pages[project+"files"] = _page(trail, "正式版 v2.1 附件", [], [back, home], detail=True)
        goals.append(target+"files")
    return pages, goals


class Dataset:
    """用同一批随机数据构造应用，并在本机单独保管目标读数与出站白名单。"""

    def __init__(self, kind, target):
        """目标只改变验收条件和允许的查询，不写入应用页面。"""
        if kind not in ("orders", "catalog") or type(target) is not int or target not in (0, 1):
            raise ValueError("未知的资料检索任务")
        self.query = NUMBERS[target] if kind == "orders" else None
        pages, goals = _orders() if kind == "orders" else _catalog()
        self.goal = goals[target]
        self.brand = "松屿工单" if kind == "orders" else "栖石资料库"
        rng = SystemRandom()
        self.allowed = set()
        self.names = {"工单号"} if self.query else set()
        codes = rng.sample(range(1000, 10000), len(pages))
        for name, screen in pages.items():
            rng.shuffle(screen["nav"])
            if screen.get("detail"):
                code, file = f"QX-{codes.pop()}", rng.choice(FILES)
                screen["lines"] = [f"交付码 {code}", f"附件 {file}"]
                if name == self.goal:
                    self.code, self.file = code, file
                    self.expected = [screen["trail"], screen["title"], *screen["lines"]]
            self.allowed.update([screen["trail"], screen["title"], *screen["lines"]])
            self.names.update(label for label, _ in screen["nav"])
        self.variant = [title for title, _ in pages["home"]["nav"]].index(
            "工单中心" if kind == "orders" else "项目分类")
        self.title = "NowTime Atlas " + token_hex(8)
        payload = json.dumps(pages, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        self.html = (_TEMPLATE.read_text("utf8").replace("NONCE", token_hex(16)).replace("TITLE", self.title)
                     .replace("KIND", kind).replace("BRAND", self.brand).replace("DATA;", payload+";"))

    def project(self, view, epoch):
        """严格投影白名单文本与可见操作。查询结果、附件和随机码不能从视图外补全。"""
        if (not isinstance(view, Surface) or not view.text or not self.allowed.issuperset(view.text)):
            raise DesktopError("拒绝转发未知的页面内容。")
        result, index = {"application": self.brand, "text": list(view.text), "actions": []}, {}
        for i, (role, name, value) in enumerate(view.controls, 1):
            if name not in self.names:
                raise DesktopError("页面控件不在本轮授权范围。")
            if role == "textbox" and name == "工单号" and self.query:
                if value:
                    if value != self.query:
                        raise DesktopError("查询输入发生改变。")
                    result["text"].append("工单号 "+value)
                    continue
                key, label = "query", "填写工单号（输入框，value 填原话中的工单号）"
            elif role == "button" and not value:
                key, label = f"b{epoch}_{i}", f"按钮 {name}"
            else:
                raise DesktopError("页面控件类型发生改变。")
            result["actions"].append(dict(id=key, label=label))
            index[key] = role, name
        return result, index


class _MeasuredPage(LocalPage):
    """在专用页面线程只读取实际事件和可见明细，不能代为操作。"""

    def measure(self):
        """原始读数不进入模型上下文。"""
        future = Future()
        self.requests.put((future,), timeout=2)
        return future.result(timeout=4)

    def _handle(self, ctx, page, *job):
        """只有独立验收可以走事件读回，其余请求走通用的页面通道。"""
        if len(job) != 1:
            return super()._handle(ctx, page, *job)
        future, = job
        try:
            self._guard(ctx, page, _Dispatch(None, self.closed))
            future.set_result(page.evaluate("() => window.measure()"))
        except Exception as exc:
            future.set_exception(exc)


class Atlas:
    """一次模型观察只能消费一次。下一步必须重读现场并领取当前可见按钮编号。"""

    def __init__(self, dataset, browser):
        """初始化时检查未发生任何探索或输入。"""
        self.data, self.browser = dataset, browser
        self.hwnd, self.startup_activated = browser.hwnd, browser.launched_active
        self.index, self.view, self.epoch = {}, None, 0
        self.steps = 0
        if self.verify()["extra"]:
            raise RuntimeError("网页初态不符")

    def validate(self):
        """核对页面实例、启动样本和原始会话。"""
        if (self.browser.hwnd != self.hwnd or self.browser.fixture != self.data.html
                or self.browser.title != self.data.title):
            raise DesktopError("隔离网页已变化。")
        self.browser.validate()

    def observe(self):
        """新观察后旧编号不再有效，未发生变化的同一视图可重复只读核对。"""
        self.validate()
        view = self.browser.capture()
        if self.view != view:
            self.epoch += 1
        payload, self.index = self.data.project(view, self.epoch)
        self.view = view
        return payload

    def perform(self, action, value, stop):
        """只能选当前视图的按钮，文本输入仅接受本轮任务的合成工单号。"""
        self.validate()
        if (type(action) is not str or action not in self.index or type(value) is not str
                or value != (self.data.query if action == "query" else "")):
            raise DesktopError("网页动作或输入未获授权。")
        role, name = self.index[action]
        view, self.view, self.index = self.view, None, {}
        self.browser.perform(view, role, name, value, stop)
        self.steps += 1

    def verify(self):
        """逐一核对明细、真实交互量、查询次数和已展开的明细数，遍历多个明细不予通过。"""
        self.validate()
        audit = self.browser.measure()
        steps = audit["clicks"] + audit["inputs"]
        correct = audit["lines"] == self.data.expected
        extra = (audit["unexpected"] or audit["inputs"] > int(bool(self.data.query))
                 or audit["opens"] > 1 or steps != self.steps or bool(audit["opens"]) != correct)
        found = (not extra and correct and audit["opens"] == 1 and steps >= 5
                 and audit["inputs"] == int(bool(self.data.query)))
        return dict(extra=extra, found=found, code=self.data.code, file=self.data.file, steps=steps,
                    variant=self.data.variant, opens=audit["opens"], inputs=audit["inputs"])


@contextmanager
def fixture(kind, channel="chrome", target=0):
    """单项独立浏览器生命周期，禁止打开网站或附加到用户配置。"""
    data = Dataset(kind, target)
    browser = _MeasuredPage(channel, data.html, data.title).start()
    try:
        browser.bind()
        yield Atlas(data, browser)
    finally:
        browser.close()
        if browser.thread.is_alive():
            raise RuntimeError("资料应用隔离进程未退出。")
