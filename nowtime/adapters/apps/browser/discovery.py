"""已授权的独立协作浏览器，按用户原话逐步查看同一文档。"""

from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
from queue import Full
import re
from time import monotonic
from types import SimpleNamespace

from nowtime.adapters.apps.browser import actions, explore, session, semantic
from nowtime.adapters.apps.browser.document_view import CHANGED, ELEMENT, IDENTITY, READ, Item, View, sensitive
from nowtime.adapters.windows import controls as uia, foreground as d, input_focus


class ReportScope:
    """在明确的失败报告查阅中，按原话限定候选。未查齐时不能改查无关分类。"""

    def __init__(self, words):
        """实际标题由筛选后的可用链接证明，不从页面提示或脚本中推断。"""
        self.header = words.partition("写字板")[0]
        self.active = all(w in self.header for w in ("报告", "筛选失败", "错误编号"))
        self.count = 2 if re.search(r"[两二2]个?错误编号", self.header) else 1
        self.filtered, self.read = False, []

    def items(self, view):
        """先筛选，详情之间必须回到同一可验证的列表。重名或缺项时停止。"""
        if not self.active:
            return view.items
        if len(self.read) == self.count:
            return ()
        if not self.filtered:
            filters = [i for i in view.items if i.kind != "search"
                       and re.fullmatch(r"(?:failed|失败)\s*\d*", i.name, re.I)]
            return tuple(filters) if len(filters) == 1 else ()
        items = [i for i in view.items if i.kind != "search" and len(i.name) >= 2
                 and re.search(re.escape(i.name) + r"(?:[，,。；;、\s]|和|再|与|随后|然后|的?详情|$)", self.header)]
        items.sort(key=lambda i: self.header.index(i.name))
        names = [i.name for i in items]
        if (len(items) != self.count or len(set(names)) != self.count or names[:len(self.read)] != self.read
                or any(a in b or b in a for a, b in zip(names, names[1:]))):
            return ()
        return (items[len(self.read)],)

    def progress(self, menu):
        """明确筛选项在列表和详情中的不同作用，不把访问动作当作已取得业务结果。"""
        left = self.count - len(self.read)
        if not left:
            route = "已按要求打开详情。用各次详情的可见读数核对结果。"
        elif not menu:
            route = "缺少符合条件的唯一链接，不得猜测或写入。"
        elif self.filtered:
            route = "筛选后的记录列表。可继续打开原话中的下一条详情。"
        elif self.read:
            route = "当前为详情。再次选择失败筛选项将返回列表，以便继续查阅其它记录。"
        else:
            route = "尚未筛选。先进入失败项列表。"
        return {"已打开详情": list(self.read), "待查数": left, "浏览位置": route}

    def applied(self, item):
        """只记录已由真实浏览器确认的操作，业务层另行核验详情内容和错误编号。"""
        if self.active:
            if self.filtered:
                self.read.append(item.name)
            self.filtered = not self.filtered


class WebSurface:
    """每轮只绑定一个明确选择的协作窗口。页面数据始终由其原有工作线程读取。"""

    def __init__(self, source, words, stop):
        """固定最初的浏览器、窗口三元组和文档版本，不接入外部浏览器或子范围。"""
        self.hwnd, self.pid, self.title = source.hwnd, source.pid, source.title
        self.words, self.stop = words, stop
        self.report = ReportScope(words)
        self.host = session.find(self.hwnd)
        if not self.host:
            raise d.DesktopError("请先打开独立协作浏览器并选择该窗口。")
        self.navigation = self.host.navigated_at
        if self.navigation >= getattr(source, "created", float("inf")):
            raise d.DesktopError(CHANGED)
        self.view, self.menu, self.epoch = None, {}, 0
        self.validate()

    def validate(self):
        """撤销授权、用户接管、标题改变或另开文档都不能接着旧计划执行。"""
        d._checkpoint(self.stop)
        host = self.host
        if (session.find(self.hwnd) is not host or host.closed.is_set() or host.stalled
                or not host.ready.is_set() or (host.hwnd, host.pid) != (self.hwnd, self.pid)
                or session.window_for(self.pid) != self.hwnd or self.navigation != host.navigated_at
                or d._target(self.hwnd) != (self.pid, self.title)):
            raise d.DesktopError(CHANGED)
        input_focus.require_background(self.hwnd)

    def observe(self):
        """重读页面，同一视图保留本轮菜单编号。原始地址、标题和输入框内容永不入模。"""
        view = self._call()
        if self.view != view:
            self.epoch += 1
            self.view = view
            self.menu = {f"{i.kind}:{self.epoch}:{n}": i for n, i in enumerate(self.report.items(view), 1)}
        result = {"可见内容": list(view.lines),
                  "actions": [{"id": key, "label": i.label} for key, i in self.menu.items()]}
        if self.report.active:
            result["报告进度"] = self.report.progress(self.menu)
        return result

    def authorize(self, key, value):
        """检索文字必须来自用户原话，禁止截断编号、拼接、覆盖或粘贴页面内容。"""
        self.validate()
        item = self.menu.get(key)
        if not item or type(value) is not str:
            raise ValueError("请依据当前页面操作。")
        if item.kind == "search":
            if (not re.fullmatch(r"[\w\u4e00-\u9fff][\w\u4e00-\u9fff .-]{0,59}", value, re.ASCII)
                    or sensitive(value) or d._FORBIDDEN_TEXT.search(value) or d._RISK.search(value)
                    or not _query(self.words, value)):
                raise ValueError("只能填写用户原话中的单个查询值。")
        elif value:
            raise ValueError("页内浏览无需输入文字。")

    def perform(self, key, value, stop):
        """一次提交后立即作废菜单。超时或缺少回读时不能重新发送。"""
        if self.stop is not stop:
            raise d.DesktopError(CHANGED)
        self.authorize(key, value)
        item, before = self.menu[key], self.view
        self.view, self.menu = None, {}
        self._call(before, item, value)
        self.report.applied(item)

    def _call(self, view=None, item=None, value=""):
        """与协作浏览器共用串行队列及取消边界，超时后拒绝新命令。"""
        self.validate()
        request = _Request(self, session._Dispatch(self.stop, self.host.closed), view, item, value)
        result = Future()
        try:
            self.host.requests.put_nowait((request, result))
        except Full:
            raise d.DesktopError("协作浏览器仍有未完成请求。") from None
        if hasattr(self.stop, "follow"):
            self.stop.follow(result)
        try:
            return result.result(timeout=6)
        except TimeoutError:
            if not result.cancel():
                self.host.stalled = True
            raise d.DesktopError("协作浏览器未响应，请核对页面后重新打开。") from None


def _query(words, value):
    """检索词仅取查询子句内的完整编号、直接宾语或加引号的值，不借用后续文档内容。"""
    for clause in re.split(r"[，。；,;！!]", words):
        if not re.search(r"查|搜|检索|找到|筛选|\b(?:search|query|find|filter)\b", clause, re.I):
            continue
        if not re.search(r"(?<![a-zA-Z0-9_-])" + re.escape(value) + r"(?![a-zA-Z0-9_-])", clause):
            continue
        if (re.fullmatch(r"(?=[\w-]*\d)[\w-]+", value, re.ASCII)
                or any(left + value + right in clause for left, right in (("「", "」"), ("“", "”"), ('"', '"')))
                or re.search(r"(?:查[询找]?|搜[索寻]?|检索|筛选|找到|\b(?:search|query|find|filter)\b)\s*"
                             + re.escape(value) + r"\s*(?:$|的)", clause, re.I)):
            return True
    return False


@dataclass(frozen=True)
class _Request:
    """一次读或一次提交，与所在会话和文档绑定。"""

    surface: WebSurface
    dispatch: session._Dispatch
    view: View | None
    item: Item | None
    value: str

    def check(self, host, ctx, page):
        """额外标签、弹窗、框架和未授权的协议不能进入本轮。"""
        d._checkpoint(self.dispatch)
        if (self.surface.host is not host or ctx.pages != [page] or page.is_closed()
                or len(page.frames) != 1 or not (page.url.split("#")[0] == "about:blank"
                                                or page.url.startswith("https://"))):
            raise d.DesktopError(CHANGED)
        self.surface.validate()

    def read(self, host, page):
        """在浏览器线程维护一个弱引用身份表，文档替换后旧表不能标记新文档。"""
        if getattr(host, "_discovery_epoch", None) != self.surface.navigation:
            previous = getattr(host, "_discovery_owner", None)
            if previous is not None:
                previous.dispose()
            host._discovery_owner = page.evaluate_handle(IDENTITY)
            host._discovery_epoch = self.surface.navigation
        return View.project(host._discovery_owner.evaluate(READ), self.surface.words, host.offline)

    def handle(self, host, ctx, page, result):
        """仅从原有协作浏览器线程调度，Playwright 对象不跨线程，错误不含页面数据。"""
        if not result.set_running_or_notify_cancel():
            return
        try:
            self.check(host, ctx, page)
            output = self.read(host, page) if self.item is None else _apply(host, ctx, page, self)
            self.check(host, ctx, page)
        except Exception as exc:
            result.set_exception(exc if isinstance(exc, d.DesktopError) else d.DesktopError(CHANGED))
        else:
            result.set_result(output)


def _anchor(api, hwnd, item, dispatch, page, box):
    """只读定位链接，不调用网页或 UIA 的点击接口。用当前渲染区、链接角色、名称和几何交叉核实。"""
    until = monotonic() + 1.2
    while True:
        try:
            snap = d._observe(api, hwnd, False, stop=dispatch)
            renderer, rect = semantic._viewport(snap)
            uia.guard(snap, dispatch, renderer)
            plane = SimpleNamespace(viewport_rect=rect)
            mapped = actions._mapped(plane, box, actions._scale(plane, page.evaluate(actions._SIZE)))
            matched = [c for c in snap.controls if c.role == 50005 and c.enabled and c.runtime_id
                       and "".join(c.name.split()) == "".join(item.name.split())
                       and all(abs(a - b) <= 5 for a, b in zip(mapped, c.box, strict=True))]
            if len(matched) == 1 and uia.recipient(snap, matched[0].center, dispatch) == renderer:
                return snap, renderer
        except d.FrameMoved:
            pass
        if monotonic() >= until:
            raise d.DesktopError("未在协作网页核实可见的页内链接。")
        page.wait_for_timeout(70)


def _bind(api, page, request, el):
    """窗口快照、命中渲染区、页面实际角色和矩形必须同时匹配。"""
    hwnd, item, dispatch = request.surface.hwnd, request.item, request.dispatch
    box = el.bounding_box()
    if not box or not el.is_visible() or not el.is_enabled():
        raise d.DesktopError(CHANGED)
    if item.kind == "fragment":
        return _anchor(api, hwnd, item, dispatch, page, box)
    role = "button" if item.kind == "visit" else "textbox"
    snap = explore._ready_snapshot(api, hwnd, role, item.name, dispatch, page.wait_for_timeout)
    renderer, control = explore._bind(snap, api, role, item.name, dispatch)
    plane = SimpleNamespace(viewport_rect=d._rect(renderer))
    mapped = actions._mapped(plane, box, actions._scale(plane, page.evaluate(actions._SIZE)))
    if any(abs(a - b) > 5 for a, b in zip(mapped, control.box, strict=True)):
        raise d.DesktopError(CHANGED)
    return snap, renderer


_FRAGMENT = """(el, hash) => {
    if (!el.isConnected || el.localName!=='a' || el.getAttribute('href')!==hash ||
        el.href.split('#')[0]!==location.href.split('#')[0] || !hash.startsWith('#')) return false;
    location.hash=hash;
    return true;
}"""


def _apply(host, ctx, page, request):
    """控件重建、用户占用或页面内容变化时放弃。只发送一次原生页内操作。"""
    if request.read(host, page) != request.view or request.item not in request.view.items:
        raise d.DesktopError(CHANGED)
    item, dispatch, owner = request.item, request.dispatch, host._discovery_owner
    node = owner.evaluate_handle(ELEMENT, item.serial)
    try:
        el = node.as_element()
        if not el:
            raise d.DesktopError(CHANGED)
        with d._session() as api:
            snap, renderer = _bind(api, page, request, el)
            url = page.url
            if request.read(host, page) != request.view:
                raise d.DesktopError(CHANGED)
            request.check(host, ctx, page)
            uia.guard(snap, dispatch, renderer)
            host.blocked = False
            host.offline_until = dispatch.deadline + .25
            try:
                if item.kind == "search" and el.input_value() != "":
                    raise d.DesktopError("查询框已被填写，请核对输入。")
                input_focus.require_background(host.hwnd)
                d.begin_input(dispatch.stop)
                d._checkpoint(dispatch)
                if item.kind == "fragment":
                    if not el.evaluate(_FRAGMENT, item.fragment):
                        raise d.DesktopError(CHANGED)
                elif item.kind == "search":
                    el.fill(request.value, timeout=800)
                    if el.input_value() != request.value:
                        raise d.DesktopError("没有核实原查询框中的内容。")
                elif item.kind == "visit":
                    el.click(timeout=800)
                else:
                    raise d.DesktopError(CHANGED)
                page.wait_for_timeout(180)
                if host.blocked or not owner.evaluate("o=>o.doc===document"):
                    raise d.DesktopError("页面尝试联网或更换文档，请核对操作结果。")
                if item.kind == "fragment":
                    if page.url != url.partition("#")[0] + item.fragment:
                        raise d.DesktopError(CHANGED)
                    request.surface.navigation = host._discovery_epoch = host.navigated_at
                elif page.url != url:
                    raise d.DesktopError(CHANGED)
                request.check(host, ctx, page)
            finally:
                host.offline_until = monotonic() + .25
    finally:
        node.dispose()
    after = request.read(host, page)
    if (after.lines, [i.label for i in after.items]) == (
            request.view.lines, [i.label for i in request.view.items]):
        raise d.DesktopError("页面未显示可核实的变化，请核对，避免重复提交。")
    return after
