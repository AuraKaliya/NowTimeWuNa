"""User-opened, isolated browser window. No connection to existing browser profiles."""

from __future__ import annotations

import os
import queue
import threading
from concurrent.futures import Future, TimeoutError
from contextvars import copy_context
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus, startup
from nowtime.paths import PATHS
from nowtime.core.observation import Takeover

_SESSIONS = {}
_PENDING = set()
_LOCK = threading.Lock()
_HOME = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>NowTime 协作浏览器</title>
<style>
body{background:#f4f6fc;font:16px "Microsoft YaHei UI";color:#273654;line-height:1.8;}
main{max-width:570px;background:white;border-radius:24px;margin:10vh auto;padding:32px 44px;box-shadow:0 8px 32px #2736540d;}
strong{color:#4656c6}h1{font-size:25px;margin:.3em 0}p{color:#566484}
label{display:block;background:#eef1ff;border-radius:12px;padding:12px 16px;margin:6px 0}
input{accent-color:#4556cc;width:18px;height:18px;vertical-align:middle}
</style><main><strong>NowTime　/　独立会话</strong><h1>打开网页后，回到桌宠选择此窗口</h1>
<p>在地址栏输入网址，保留一个标签页。网页就绪后，在桌宠中刷新窗口列表，选择这个窗口和「自主操作」。</p>
<label><input type="checkbox"> 显示网格</label><label><input type="checkbox"> 显示标尺</label>
<p>也可以直接在这里试说“先勾选显示网格，再勾选显示标尺”。请避开敏感内容。关闭浏览器或退出桌宠后，此次独立会话结束。</p></main></html>"""


def _env():
    tmp = str(PATHS.cache / "tmp")
    Path(tmp).mkdir(parents=True, exist_ok=True)
    result = {
        k: v
        for k, v in os.environ.items()
        if not any(
            word in k.upper()
            for word in ("KEY", "SECRET", "PASS", "CREDENTIAL", "TOKEN", "PROXY", "COOKIE", "AUTH")
        )
    }
    result.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp)
    return result


def window_for(pid):
    result = []

    def check(h, _):
        try:
            if (
                win32process.GetWindowThreadProcessId(h)[1] == pid
                and gui.GetClassName(h) == "Chrome_WidgetWin_1"
                and gui.IsWindowVisible(h)
                and not gui.GetWindow(h, wc.GW_OWNER)
            ):
                result.append(h)
        except gui.error:
            pass
        return True

    gui.EnumWindows(check, None)
    return result[0] if len(result) == 1 else 0


def find(hwnd):
    if not hwnd or not gui.IsWindow(hwnd):
        return None
    with _LOCK:
        return _SESSIONS.get(d.foreground_root(hwnd))


def close_all():
    """退出期间同时撤销尚在启动的请求，避免等待首个窗口回收时另一个窗口才开始出现。"""
    with _LOCK:
        sessions = _PENDING.union(_SESSIONS.values())
        for session in sessions:
            session.closed.set()
    for session in sessions:
        session.close()


def _background_page(devtools, ctx):
    """只在这个全新隔离实例的唯一空上下文建窗，不退回默认会激活的 new_page。"""
    ids = devtools.send("Target.getBrowserContexts")["browserContextIds"]
    if ctx.pages or len(ids) != 1 or not ids[0]:
        raise d.DesktopError("无法核实独立浏览器的空白会话。")
    with ctx.expect_page(timeout=8000) as opened:
        target = devtools.send("Target.createTarget", {
            "url": "about:blank", "browserContextId": ids[0],
            "newWindow": True, "background": True, "focus": False,
        })["targetId"]
    page = opened.value
    channel = ctx.new_cdp_session(page)
    try:
        info = channel.send("Target.getTargetInfo")["targetInfo"]
        if (not target or info.get("targetId") != target or info.get("browserContextId") != ids[0]
                or ctx.pages != [page] or page.is_closed()):
            raise d.DesktopError("新开的浏览器窗口或标签不一致。")
    finally:
        channel.detach()
    return page


class _Dispatch:
    """An expired request must not click after a slow renderer recovers."""

    def __init__(self, stop, closed):
        self.stop, self.closed = stop, closed
        self.deadline = monotonic() + 5
        self._origin = copy_context()

    def progress(self, fraction, pressed):
        """浏览器线程只转交进度，按原请求上下文寻址虚拟指针。"""
        from nowtime.application.actions.pointer import progress
        self._origin.run(progress, fraction, pressed)

    def is_set(self):
        return (
            self.closed.is_set()
            or (self.stop is not None and self.stop.is_set())
            or monotonic() >= self.deadline
        )


class Browser:
    """All Playwright objects stay on their own sync driver thread."""

    def __init__(self, channel="chrome", *, fixture_html=None):
        if channel not in ("chrome", "msedge"):
            raise ValueError("请选择 Chrome 或 Edge。")
        self.channel = channel
        self.fixture = fixture_html
        self._offline = bool(fixture_html)
        self.hwnd = self.pid = 0
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.error = ""
        self.launched_active = False
        self.stalled = False
        self.requests = queue.Queue(maxsize=1)
        self.block_until = 0.0
        self.offline_until = 0.0
        self.blocked = False
        self.navigated_at = 0.0
        self.thread = threading.Thread(target=self._main, daemon=True, name="NowTime isolated browser")

    @property
    def offline(self):
        """沿用创建时固定的隔离网络策略，不根据后续页面内容推测。"""
        return self._offline

    def start(self):
        """开始监听退出请求早于启动浏览器线程，尚未就绪的窗口不进入选择表。"""
        with _LOCK:
            self.thread.start()
            _PENDING.add(self)
        return self

    def close(self):
        self.closed.set()
        if self.thread.is_alive() and threading.current_thread() != self.thread:
            self.thread.join(timeout=7)

    def _prepare(self, devtools, ctx):
        """在工作线程监测整个开窗期。发现短暂激活也拒绝交付，绝不把焦点切回。"""
        watch = startup.StartupWatch(self.pid)
        try:
            with watch:
                d._checkpoint(self.closed)
                page = _background_page(devtools, ctx)
                watch.verify()
                d._checkpoint(self.closed)
                page.on("framenavigated", self._navigated)
                page.set_default_timeout(1250)
                page.set_content(self.fixture or _HOME, wait_until="domcontentloaded")
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    watch.verify()
                    d._checkpoint(self.closed)
                    self.hwnd = window_for(self.pid)
                    if self.hwnd:
                        break
                    sleep(0.08)
                if not self.hwnd:
                    raise d.DesktopError("没找到独立浏览器的窗口，请重试。")
                input_focus.require_background(self.hwnd)
                if gui.IsIconic(self.hwnd):
                    gui.ShowWindow(self.hwnd, wc.SW_SHOWNOACTIVATE)
                if self.fixture:
                    import win32api

                    gui.SetWindowPos(
                        self.hwnd, wc.HWND_BOTTOM, max(20, win32api.GetSystemMetrics(0) - 905), 46,
                        0, 0, wc.SWP_NOACTIVATE | wc.SWP_NOSIZE | wc.SWP_SHOWWINDOW,
                    )
                # 首次绘制可能晚于 set_content，不能绑定临时的 about:blank 标题。
                last = None
                until = monotonic() + 5
                while monotonic() < until:
                    page.wait_for_timeout(100)
                    watch.verify()
                    d._checkpoint(self.closed)
                    caption = gui.GetWindowText(self.hwnd)
                    title = page.title()
                    if title and title in caption and caption == last:
                        if ctx.pages != [page] or self.hwnd != window_for(self.pid):
                            raise d.DesktopError("独立浏览器启动期间已切换。")
                        input_focus.require_background(self.hwnd)
                        return page
                    last = caption
                raise d.DesktopError("网页尚未就绪，请重新打开独立浏览器。")
        finally:
            self.launched_active = watch.activated

    def _main(self):
        try:
            d._checkpoint(self.closed)
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                args = [
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-sync",
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--disable-notifications",
                    "--window-size=840,710",
                    "--disable-features=msEdgeFirstRunExperience,msEdgeWelcomePage",
                ]
                if self.offline:
                    args += [
                        "--host-resolver-rules=MAP * ~NOTFOUND",
                        "--proxy-server=127.0.0.1:1",
                    ]
                d._checkpoint(self.closed)
                browser = pw.chromium.launch(
                    channel=self.channel,
                    headless=False,
                    env=_env(),
                    args=args,
                    chromium_sandbox=True,
                    ignore_default_args=["--disable-popup-blocking"],
                    timeout=15000,
                )
                try:
                    d._checkpoint(self.closed)
                    devtools = browser.new_browser_cdp_session()
                    processes = devtools.send("SystemInfo.getProcessInfo")["processInfo"]
                    self.pid = next(p["id"] for p in processes if p["type"] == "browser")
                    ctx = browser.new_context(
                        no_viewport=True,
                        accept_downloads=False,
                        offline=self.offline,
                        service_workers="block",
                    )
                    ctx.route("**/*", self._route)
                    page = self._prepare(devtools, ctx)
                    devtools.detach()
                    with _LOCK:
                        d._checkpoint(self.closed)
                        _PENDING.discard(self)
                        _SESSIONS[self.hwnd] = self
                    self.ready.set()
                    while (
                        not self.closed.is_set() and gui.IsWindow(self.hwnd) and browser.is_connected()
                    ):
                        try:
                            job = self.requests.get(timeout=0.08)
                        except queue.Empty:
                            if not ctx.pages:
                                break
                            ctx.pages[0].wait_for_timeout(5)
                            continue
                        if len(job) == 2:
                            from nowtime.adapters.apps.browser import discovery

                            discovery.handle(self, ctx, page, *job)
                        else:
                            self._handle(ctx, page, *job)
                finally:
                    browser.close()
        except Exception as exc:
            if not self.ready.is_set():
                self.error = (
                    str(exc)
                    if isinstance(exc, d.DesktopError)
                    else "无法启动独立浏览器。请检查已安装的浏览器和项目依赖。"
                )
                if self.fixture:
                    print("Fixture startup error", type(exc).__name__, flush=True)
        finally:
            with _LOCK:
                _PENDING.discard(self)
                if _SESSIONS.get(self.hwnd) is self:
                    del _SESSIONS[self.hwnd]
            self.closed.set()
            self.ready.set()

    def _navigated(self, frame):
        """相同标题也可能对应新文档。只记时间，不保留地址或页面内容。"""
        self.navigated_at = monotonic()

    def _route(self, route):
        # Stop an automatic click from following an unexpected new document.
        # User navigation outside the short dispatch interval remains available.
        now = monotonic()
        if now < self.offline_until or (now < self.block_until and route.request.is_navigation_request()):
            self.blocked = True
            route.abort()
        else:
            route.continue_()

    def _handle(self, ctx, page, snap, renderer, control, action, stop, result):
        if not result.set_running_or_notify_cancel():
            return
        try:
            from nowtime.adapters.apps.browser import actions as web_actions

            d._checkpoint(stop)
            if (
                self.closed.is_set()
                or ctx.pages != [page]
                or page.is_closed()
                or window_for(self.pid) != self.hwnd
            ):
                raise d.DesktopError("只支持最初打开的协作网页，请关闭额外标签页和弹窗。")
            if self.navigated_at >= snap.created:
                raise d.DesktopError("网页内容已切换，请依据最新页面重新观察。")
            if (
                d.foreground_root(snap.hwnd) != self.hwnd
                or not d.within(snap.hwnd, renderer)
                or not gui.IsWindowVisible(renderer)
            ):
                raise d.DesktopError("网页已切换或隐藏，请重新观察。")
            if d._target(snap.hwnd) != (snap.pid, snap.title) or d._rect(snap.hwnd) != snap.rect:
                raise d.DesktopError("网页位置或标题已变化，已暂停。")
            plane = SimpleNamespace(**vars(snap), viewport_rect=d._rect(renderer))
            if gui.GetForegroundWindow() == self.hwnd:
                raise Takeover("已切换到浏览器，后台操作暂停。")
            self.blocked = False
            self.block_until = stop.deadline + 0.25
            try:

                def recheck():
                    """每次提交前复核独立页面、窗口及输入归属。"""
                    if (
                        ctx.pages != [page]
                        or self.blocked
                        or page.is_closed()
                        or self.navigated_at >= snap.created
                        or window_for(self.pid) != self.hwnd
                        or not gui.IsWindowVisible(renderer)
                        or not d.within(snap.hwnd, renderer)
                        or d.foreground_root(snap.hwnd) != self.hwnd
                        or d._rect(snap.hwnd) != snap.rect
                        or d._rect(renderer) != plane.viewport_rect
                        or d._target(snap.hwnd) != (snap.pid, snap.title)
                    ):
                        raise d.DesktopError("网页已变化，已暂停。")
                    input_focus.require_background(self.hwnd)
                    d._checkpoint(stop)
                    d.begin_input(stop.stop)

                verified = web_actions.invoke(page, plane, control, action, stop, before_apply=recheck)
                page.wait_for_timeout(45)
                if self.blocked or ctx.pages != [page] or page.is_closed() or self.navigated_at >= snap.created:
                    raise d.DesktopError("网页尝试打开新页面，已停止本轮。")
                input_focus.require_background(self.hwnd)
                d._checkpoint(stop)
            finally:
                self.block_until = monotonic() + 0.25
        except Exception as exc:
            result.set_exception(
                exc
                if isinstance(exc, d.DesktopError)
                else d.DesktopError("网页已变化或无法确认控件，请重新观察。")
            )
        else:
            result.set_result(verified is True)

    def invoke(self, snap, renderer, control, action, stop):
        if self.stalled or self.closed.is_set():
            raise d.DesktopError("协作浏览器未响应，请重新打开独立窗口。")
        job = _Dispatch(stop, self.closed)
        d._checkpoint(job)
        result = Future()
        try:
            self.requests.put_nowait((snap, renderer, control, action, job, result))
        except queue.Full:
            raise d.DesktopError("网页仍在执行上一步，请稍后重试。") from None
        if hasattr(stop, "follow"):
            stop.follow(result)
        while not job.is_set():
            try:
                return result.result(timeout=0.04)
            except TimeoutError:
                continue
        if not result.cancel() and monotonic() >= job.deadline:
            self.stalled = True
        raise d.DesktopError("网页操作已中断，结果未确认，请核对网页。")
