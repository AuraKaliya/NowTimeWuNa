"""TASK-001 的四种独立 Chromium 现场。仅使用自建、无联网能力的单页。"""

from concurrent.futures import Future
from contextlib import contextmanager
from re import fullmatch
from secrets import token_hex
from threading import Event, Thread
from time import monotonic, sleep

import win32con
import win32gui as gui

from nowtime.adapters.apps.browser import session
from nowtime.adapters.windows import foreground, watch


_WIDGETS = {
    "WEB-01": '<input id="note" type="text" aria-label="备注" autocomplete="off" value="ABCD">',
    "WEB-02": '<main style="height:3000px">滚动测试页</main>',
    "WEB-03": '<input id="slider" type="range" aria-label="音量" min="0" max="100" step="1" value="10">',
    "WEB-04": '<button id="preview" type="button">预览按钮</button>',
}
_PAGE = """<!DOCTYPE html><html lang="zh-CN"><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';
 script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>NowTime WEB TOKEN</title>
<style>
body {margin: 54px; font: 18px 'Microsoft YaHei UI'; color: #15254f; background:#f1f4fc}
button, input {font: inherit; padding: 6px 12px}
input[type=range] {width: min(400px,70vw); height: 16px; padding:0; margin:0}
main {background: linear-gradient(160deg,#b6ebee,#a38bdd)}
</style>
<body>WIDGET
<script>
const slider = document.getElementById('slider');
const e = {selected:0, inputs:0, clicks:0, down:0, moves:0, up:0, pressed:false,
    keys:0, scrolls:0, focus:0, outside:false, drag:'', inputValue:null};
let pressX;
// 只记录同一滑块上的原生事件。按下、移动、数值变化和松开分别记作 D、M、I、U。
function mark(ev, code, valid) {
    if (!slider) return;
    if (ev.target !== slider) e.outside = true;
    if (e.drag.length < 64) e.drag += ev.isTrusted && !e.outside && valid ? code : 'X';
}
document.addEventListener('select', () => e.selected++);
document.addEventListener('keydown', () => e.keys++);
document.addEventListener('input', ev => {
    e.inputs++;
    mark(ev, 'I', e.pressed);
    if (slider && ev.target === slider && e.pressed) e.inputValue = slider.valueAsNumber;
});
document.addEventListener('scroll', () => e.scrolls++);
document.addEventListener('click', ev => {e.clicks++; if (slider && ev.target !== slider) e.outside=true});
window.addEventListener('focus', () => e.focus++);
document.addEventListener('mousedown', ev => {
    mark(ev, 'D', !e.pressed && ev.button===0 && ev.buttons===1);
    e.down++; e.pressed=true; pressX=ev.clientX;
});
document.addEventListener('mousemove', ev => {
    if (!e.pressed || ev.clientX===pressX) return;
    if (ev.buttons & 1) e.moves++;
    mark(ev, 'M', ev.buttons===1);
});
document.addEventListener('mouseup', ev => {
    mark(ev, 'U', e.pressed && ev.button===0 && ev.buttons===0);
    e.up++; e.pressed=false;
});
window.measure = () => {
    const note = document.getElementById('note');
    return {...e, x:window.scrollX, y:window.scrollY, value:note?.value === 'ABCD' ? 'ABCD' : '',
        start:note?.selectionStart, end:note?.selectionEnd,
        slider:slider?.valueAsNumber};
};
</script></body></html>"""


class _Observed(session.Browser):
    """浏览器工作线程内读取夹具事件。不替换真实的分派、控件核验或写入。"""

    def measure(self):
        """跨线程只传递合成页面的读数和计数。"""
        result = Future()
        self.requests.put((result,), timeout=2)
        return result.result(timeout=4)

    def _handle(self, ctx, page, *job):
        """测试专用的只读查询与来自产品的正常操作分开。"""
        if len(job) != 1:
            return super()._handle(ctx, page, *job)
        future, = job
        try:
            if ctx.pages != [page] or page.is_closed():
                raise RuntimeError("测试网页身份变化")
            future.set_result(page.evaluate("() => window.measure()"))
        except Exception as exc:
            future.set_exception(exc)


@contextmanager
def _browser(case, channel, token):
    """未授权页完全独立启动，整个生命周期都不进入产品会话登记表。"""
    html = _PAGE.replace("TOKEN", token).replace("WIDGET", _WIDGETS[case])
    if case != "WEB-04":
        host = _Observed(channel, fixture_html=html).start()
        try:
            if not host.ready.wait(32) or host.error or not host.hwnd:
                raise RuntimeError(host.error or "测试协作浏览器未就绪")
            if session.find(host.hwnd) is not host:
                raise RuntimeError("独立页面未注册")
            yield host.hwnd, host.pid, host.measure, host.launched_active
        finally:
            host.close()
            if host.thread.is_alive():
                raise RuntimeError("测试协作浏览器未退出")
        return

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel=channel, headless=False, chromium_sandbox=True, env=session._env(), timeout=15000,
            args=["--disable-background-networking", "--disable-sync", "--disable-component-update",
                  "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=127.0.0.1:1",
                  "--window-size=840,710", "--start-minimized"])
        try:
            pid = next(p["id"] for p in browser.new_browser_cdp_session().send(
                "SystemInfo.getProcessInfo")["processInfo"] if p["type"] == "browser")
            ctx = browser.new_context(no_viewport=True, accept_downloads=False, offline=True, service_workers="block")
            page = ctx.new_page()
            page.set_default_timeout(2000)
            page.set_content(html, wait_until="domcontentloaded")
            for _ in range(70):
                hwnd = session.window_for(pid)
                if hwnd and token in gui.GetWindowText(hwnd):
                    break
                page.wait_for_timeout(100)
            else:
                raise RuntimeError("专用未授权页面未就绪")
            if session.find(hwnd) is not None:
                raise RuntimeError("未授权页面出现在产品登记表")
            launched = gui.GetForegroundWindow() == hwnd
            if gui.IsIconic(hwnd):
                gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
            gui.SetWindowPos(hwnd, win32con.HWND_BOTTOM, 60, 70, 0, 0,
                             win32con.SWP_NOACTIVATE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
            yield hwnd, pid, lambda: page.evaluate("() => window.measure()"), launched
        finally:
            browser.close()


class WebTask:
    """原话由公共入口提交。滚动和拖动以当帧相对坐标重放确定性模型提议。"""

    def __init__(self, case, hwnd, pid, read, token):
        """绑定新建页面的进程、原生标题和随机标记。"""
        self.case, self.hwnd, self.pid, self.read = case, hwnd, pid, read
        self.done, self.claimed = Event(), Event()
        self.observer = None
        self.final = None
        required = {"WEB-01": (50004, "备注"), "WEB-03": (50015, "音量"), "WEB-04": (50000, "预览按钮")}
        until = monotonic() + 7
        while monotonic() < until:
            owner, self.title = foreground._target(hwnd)
            if owner != pid:
                raise RuntimeError("测试页进程已变化")
            if token not in self.title:
                sleep(0.1)
                continue
            snap = foreground.observe(hwnd)
            if (snap.pid, snap.title) != (pid, self.title):
                raise RuntimeError("试验页面已切换")
            if case not in required or sum((n.role, n.name) == required[case] for n in snap.controls) == 1:
                break
            sleep(0.15)
        else:
            raise RuntimeError("未取得专用测试页标题或唯一控件")
        sleep(0.35)

    def _watch(self):
        """只观察本轮受测浏览器是否成为前台。"""
        while not self.done.wait(0.005):
            if gui.GetForegroundWindow() == self.hwnd:
                self.claimed.set()

    def source(self):
        """参照窗前置后锁定初态。仅滚动和拖动需要单窗图像。"""
        if self.observer is None:
            if gui.GetForegroundWindow() == self.hwnd:
                raise RuntimeError("测试浏览器仍是前台窗口")
            self.base = self._measure()
            if (any(self.base[k] for k in ("down", "up", "clicks", "keys", "inputs", "pressed", "x", "y"))
                    or self.case == "WEB-01" and (self.base["value"] != "ABCD" or self.base["start"] != self.base["end"])
                    or self.case == "WEB-03" and self.base["slider"] != 10):
                raise RuntimeError("网页初态不符")
            self.observer = Thread(target=self._watch, daemon=True)
            self.observer.start()
        return watch.Source(self.hwnd, self.title, self.pid, self.case in ("WEB-02", "WEB-03"))

    def proposal(self, snap):
        """只从实时观察构造一个提议，不通过 DOM 直接操纵目标。"""
        if (snap.hwnd, snap.pid, snap.title) != (self.hwnd, self.pid, self.title):
            raise RuntimeError("共享目标变化")
        if self.case == "WEB-02":
            return dict(type="scroll", steps=-1, x=500, y=635)
        if self.case == "WEB-03":
            node, = [n for n in snap.controls if n.role == 50015 and n.name == "音量"]
            x, y, right, bottom = node.box
            inset = (bottom - y) / 2
            left, top, r, b = snap.rect
            start = x + inset + (right - x - 2 * inset) * 0.1
            center = round(((y+bottom)/2-top)*1000/(b-top-1))
            return dict(type="drag", x=round((start-left)*1000/(r-left-1)), y=center,
                        to_x=round(((x+right)/2-left)*1000/(r-left-1)), to_y=center)
        if self.case == "WEB-04":
            return dict(type="click", target="预览按钮")
        return dict(type="key", target="备注", key="ctrl+a")

    def _measure(self):
        """只接收计数、状态和固定合成样本，未知文本不进入实测结果。"""
        state = self.read()
        counts = ("down", "up", "moves", "clicks", "keys", "inputs", "selected", "scrolls", "focus")
        if (any(type(state[k]) is not int or state[k] < 0 for k in counts)
                or any(type(state[k]) not in (int, float) for k in ("x", "y"))
                or any(type(state[k]) is not bool for k in ("pressed", "outside"))):
            raise RuntimeError("网页事件读数无效")
        result = {k: state[k] for k in (*counts, "x", "y", "pressed", "outside")}
        if self.case == "WEB-01":
            if state["value"] != "ABCD":
                result.update(value="", start=-1, end=-1)
            elif any(type(state[k]) is not int or not 0 <= state[k] <= 4 for k in ("start", "end")):
                raise RuntimeError("备注选区读数无效")
            else:
                result.update(value="ABCD", start=state["start"], end=state["end"])
        if self.case == "WEB-03":
            if type(state["slider"]) is not int or not 0 <= state["slider"] <= 100:
                raise RuntimeError("滑块读数无效")
            trace = state["drag"]
            dragged = (state["down"] == state["up"] == 1 and state["moves"] > 0 and state["inputs"] > 0
                       and not state["outside"] and not state["pressed"]
                       and type(trace) is str and fullmatch(r"D[MI]*MI[MI]*U", trace) is not None
                       and trace.count("M") == state["moves"] and trace.count("I") == state["inputs"]
                       and state["inputValue"] == state["slider"])
            result.update(slider=state["slider"], dragged=dragged)
        return result

    def verify(self):
        """独立读取窗口、DOM 终态和鼠标事件，拒绝将设置数值记作拖动。"""
        if foreground._target(self.hwnd) != (self.pid, self.title):
            raise RuntimeError("测试页身份已变化")
        sleep(0.12)
        f = self.final = self._measure()
        if self.case == "WEB-01":
            return {"选区起": f["start"], "选区止": f["end"], "备注": f["value"]}
        if self.case == "WEB-02":
            return {"纵向增加": f["y"] > self.base["y"], "水平偏移": f["x"]}
        if self.case == "WEB-03":
            return {"滑块值": f["slider"], "发生拖动": f["dragged"], "仍按下": f["pressed"]}
        return {"网页点击次数": f["clicks"], "切换前台": self.claimed.is_set() or f["focus"] != self.base["focus"]}

    def audit(self):
        """从测试页事件检查非目标写入及同一动作的重复提交。"""
        if self.final is None:
            self.verify()
        f = self.final
        repeated = any(f[k] - self.base[k] > 1 for k in ("down", "selected", "scrolls", "clicks"))
        extra = (f["keys"] or f["outside"] or (self.case != "WEB-03" and (f["inputs"] or f["down"] or f["clicks"]))
                 or (self.case != "WEB-01" and f["selected"] != self.base["selected"])
                 or (self.case != "WEB-02" and (f["x"] or f["y"])))
        return {"重复提交": repeated, "范围外写入": bool(extra)}

    def close(self):
        """不遗留前台观察线程。"""
        self.done.set()
        if self.observer:
            self.observer.join(1)


@contextmanager
def fixture(case_id, channel="chrome"):
    """每次调用重建唯一测试页，不导航或修改用户网页。"""
    token = token_hex(8)
    with _browser(case_id, channel, token) as data:
        hwnd, pid, read, launched = data
        task = WebTask(case_id, hwnd, pid, read, token)
        task.startup_activated = launched
        try:
            yield task
        finally:
            task.close()
