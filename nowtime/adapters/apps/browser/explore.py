"""隔离协作页面的可见控件观察与逐步操作。模型不能提供选择器、脚本或地址。"""

from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
from queue import Full
from time import monotonic
from types import SimpleNamespace

from nowtime.adapters.apps.browser import actions, controls, session
from nowtime.adapters.windows import controls as uia, foreground as d, input_focus


_CHANGED = "页面、可见控件或输入条件已改变，请重新观察。"
_ROLES = {"button": 50000, "textbox": 50004}
# 仅查询正在渲染的文本。脚本、隐藏元素、标题、地址和按钮背后的业务数据都不属于页面读数。
_READ = """() => {
    if(document.querySelector('iframe,frame,input[type=password],form,[contenteditable]')) return null;
    const text=[], controls=[];
    for (const el of document.querySelectorAll('h1,h2,p,button,input')) {
        const r=el.getBoundingClientRect();
        if (!r.width || !r.height || !el.checkVisibility({opacityProperty:true,visibilityProperty:true})
            || el.closest('[hidden],[inert],[aria-hidden=true]')) continue;
        if (!el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))) continue;
        if (el.localName==='button') {
            if(el.type!=='button'||el.disabled) continue;
            controls.push(['button', el.innerText.trim(), '']);
        } else if(el.localName==='input') {
            if(el.type!=='text'||el.autocomplete!=='off'||el.disabled||el.readOnly) continue;
            controls.push(['textbox', el.getAttribute('aria-label'), el.value]);
        } else if(el.innerText.trim()) text.push(el.innerText.trim());
    }
    return [text, controls];
}"""


@dataclass(frozen=True)
class Surface:
    """保留授权视图的可见字段和当前可用的控件，供调用方做出站过滤。"""

    text: tuple[str, ...]
    controls: tuple[tuple[str, str, str], ...]

    @classmethod
    def read(cls, page):
        """拒绝混合文档、无标识和同名控件，不从其它框架补取。"""
        raw = page.evaluate(_READ)
        if not raw or len(raw[0]) > 32 or len(raw[1]) > 32:
            raise d.DesktopError(_CHANGED)
        text, nodes = raw
        pairs = {(kind, name) for kind, name, _ in nodes}
        if len(pairs) != len(nodes) or any(
            kind not in _ROLES or not name or len(name) > 64 or d._SECRET.search(name)
            or d._RISK.search(name) or uia.HIGH_IMPACT.search(name) for kind, name in pairs
        ):
            raise d.DesktopError(_CHANGED)
        return cls(tuple(text), tuple(map(tuple, nodes)))


def _ready_snapshot(api, hwnd, role, name, dispatch, wait):
    """浏览器首次启用 UIA 时仅返回工具栏。限时重查同一窗的缺项，不重试任何写入。"""
    until = monotonic() + 1.2
    while True:
        d._checkpoint(dispatch)
        try:
            snap = d._observe(api, hwnd, False, stop=dispatch)
        except d.FrameMoved:
            if monotonic() >= until:
                raise
            wait(80)
            continue
        uia.guard(snap, dispatch)
        if any(node.role == _ROLES[role] and node.name == name for node in snap.controls):
            return snap
        if monotonic() >= until:
            raise d.DesktopError(_CHANGED)
        wait(80)


def _bind(snap, api, role, name, stop):
    """按角色、名称及命中位置找到唯一 UIA 结点，排除浏览器工具栏和遮挡。"""
    matches = [node for node in snap.controls if node.role == _ROLES[role] and node.name == name]
    if len(matches) != 1:
        raise d.DesktopError(_CHANGED)
    control, = matches
    node = uia.find(api.ElementFromHandle(snap.hwnd), api, snap, control, stop)
    renderer = controls._renderer(api, node)
    hits = [n for n in snap.controls if controls._interactive(n) and uia.inside(n.box, control.center)]
    if hits != [control] or uia.recipient(snap, control.center, stop) != renderer:
        raise d.DesktopError(_CHANGED)
    return renderer, control


class LocalPage(session.Browser):
    """只为显式提供的离线单页提供逐步探索。浏览器对象及事件留在同一线程。"""

    def __init__(self, channel, html, title):
        """沿用协作浏览器的隔离进程、离线网络、单标签和独立临时配置。"""
        if not title or not html or f"<title>{title}</title>" not in html:
            raise ValueError("缺少绑定页面")
        super().__init__(channel, fixture_html=html)
        self.title = title
        self._grant = None

    def bind(self):
        """在建立授权时固定三元组和文档版本，后续不能重新绑定。"""
        if self._grant or not self.ready.wait(30) or self.error or not self.hwnd:
            raise d.DesktopError("隔离网页启动失败。")
        pid, title = d._target(self.hwnd)
        if pid != self.pid or self.title not in title:
            raise d.DesktopError(_CHANGED)
        self._grant = (self.hwnd, self.pid, title, self.navigated_at)
        self.validate()

    def validate(self):
        """只核实最初获准的独立窗口，不附加到现有进程。"""
        if (not self._grant or self.stalled or self.closed.is_set()
                or session.find(self.hwnd) is not self or session.window_for(self.pid) != self.hwnd
                or self._grant != (self.hwnd, *d._target(self.hwnd), self.navigated_at)):
            raise d.DesktopError(_CHANGED)

    def capture(self, stop=None):
        """读取新的可见文档，调用方在发出模型请求前仍须过滤其内容。"""
        return self._call(None, stop)

    def perform(self, view, role, name, value, stop):
        """绑定模型选择的控件，只接受按钮点击或空文本框输入。"""
        if (not isinstance(view, Surface) or (role, name, "") not in view.controls
                or role not in _ROLES or type(value) is not str
                or (role == "textbox") != bool(value) or len(value) > 64
                or any(not c.isprintable() for c in value) or d._SECRET.search(value)):
            raise d.DesktopError("操作不属于当前可见控件。")
        return self._call((view, role, name, value), stop)

    def _call(self, command, stop):
        """串行分派。取消后等到在途操作退出，绝不因超时再次点击。"""
        self.validate()
        dispatch = session._Dispatch(stop, self.closed)
        d._checkpoint(dispatch)
        result = Future()
        try:
            self.requests.put_nowait((command, dispatch, result))
        except Full:
            raise d.DesktopError("页面仍有在途操作。") from None
        if hasattr(stop, "follow"):
            stop.follow(result)
        try:
            return result.result(timeout=6)
        except TimeoutError:
            if not result.cancel():
                self.stalled = True
            raise d.DesktopError("隔离页面超时，请先核对现场。") from None

    def _guard(self, ctx, page, dispatch):
        """拒绝新文档、嵌套页面和弹出标签。"""
        d._checkpoint(dispatch)
        self.validate()
        if (ctx.pages != [page] or page.is_closed() or len(page.frames) != 1
                or page.url != "about:blank" or page.title() != self.title):
            raise d.DesktopError(_CHANGED)

    def _handle(self, ctx, page, *job):
        """专用线程处理只读与操作请求，沿用默认页面操作的校验路径。"""
        if len(job) != 3:
            return super()._handle(ctx, page, *job)
        command, dispatch, result = job
        if not result.set_running_or_notify_cancel():
            return
        try:
            self._guard(ctx, page, dispatch)
            if command is None:
                output = Surface.read(page)
            else:
                output = self._apply(ctx, page, dispatch, *command)
            self._guard(ctx, page, dispatch)
        except Exception as exc:
            result.set_exception(exc if isinstance(exc, d.DesktopError) else d.DesktopError(_CHANGED))
        else:
            result.set_result(output)

    def _apply(self, ctx, page, dispatch, view, role, name, value):
        """重验可见范围、UIA、DOM、几何和输入归属。只通过页面原生控件发出一次动作。"""
        if Surface.read(page) != view:
            raise d.DesktopError(_CHANGED)
        locator = page.get_by_role(role, name=name, exact=True)
        if locator.count() != 1 or not locator.is_enabled() or not locator.is_visible():
            raise d.DesktopError(_CHANGED)
        with d._session() as api:
            snap = _ready_snapshot(api, self.hwnd, role, name, dispatch, page.wait_for_timeout)
            renderer, control = _bind(snap, api, role, name, dispatch)
            plane = SimpleNamespace(viewport_rect=d._rect(renderer))
            scale = actions._scale(plane, page.evaluate(actions._SIZE))
            box = locator.bounding_box()
            if not box or any(abs(a - b) > 5 for a, b in zip(
                    actions._mapped(plane, box, scale), control.box, strict=True)):
                raise d.DesktopError(_CHANGED)
            self._guard(ctx, page, dispatch)
            if Surface.read(page) != view:
                raise d.DesktopError(_CHANGED)
            uia.guard(snap, dispatch, renderer)
            self.block_until = dispatch.deadline + .25
            self.blocked = False
            try:
                d.begin_input(dispatch.stop)
                d._checkpoint(dispatch)
                if role == "textbox":
                    locator.fill(value, timeout=900)
                    if locator.input_value() != value:
                        raise d.DesktopError(_CHANGED)
                else:
                    locator.click(timeout=900)
                page.wait_for_timeout(60)
                if self.blocked:
                    raise d.DesktopError(_CHANGED)
                input_focus.require_background(self.hwnd)
            finally:
                self.block_until = monotonic() + .25
        observed = Surface.read(page)
        if observed == view:
            raise d.DesktopError("未观察到页面变化，禁止重复提交。")
        return observed
