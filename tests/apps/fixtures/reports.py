"""用已安装的 Playwright 报告程序浏览随机测试数据。不开服务器，不复制第三方文件入库。"""

from base64 import b64encode
from concurrent.futures import Future
from contextlib import contextmanager
from io import BytesIO
import json
import re
from zipfile import ZipFile
from pathlib import Path
from secrets import randbelow, token_hex
from time import monotonic
from urllib.parse import parse_qs

import playwright
import win32gui as gui

from nowtime.adapters.apps.browser import session
from nowtime.adapters.windows import foreground, input_focus
from nowtime.core.observation import DesktopError


TITLES = ("南区结算", "北区发票", "东区入库", "西区调拨")


def html(token, codes):
    """只生成报告输入数据。使用本机自带的 HTML 报告阅读器原版脚本、样式和路由。"""
    base = Path(playwright.__file__).parent / "driver/package/lib/vite/htmlReport"
    report = {"metadata": {}, "startTime": 1770000000000, "duration": 3500,
              "projectNames": ["Desktop"], "errors": [], "files": [], "options": {"title": "Playwright Report " + token}}
    report["stats"] = dict(total=4, expected=2, unexpected=2, skipped=0, flaky=0, ok=False)
    records = {}
    order = [0, 1, 2, 3]
    if randbelow(2):
        order.reverse()
    for n in order:
        # 随机标识保留 64 位随机量，分开两段以免合成链接偶然生成 11 位连续数字。
        title, key, file = TITLES[n], token_hex(4) + "a" + token_hex(4), f"case-{n+1}.spec.ts"
        failed = n < 2
        entry = dict(testId=key + "-1", title=title, path=[], projectName="Desktop",
                     location=dict(file=file, line=5, column=1), annotations=[], tags=[],
                     outcome="unexpected" if failed else "expected", ok=not failed, duration=1200+n)
        stats = dict(total=1, expected=int(not failed), unexpected=int(failed), skipped=0, flaky=0, ok=not failed)
        item = dict(fileId=key, fileName=file, stats=stats)
        result = dict(annotations=[], attachments=[], steps=[], retry=0, startTime=report["startTime"], duration=1200+n,
                      status="failed" if failed else "passed",
                      errors=[{"message": "Error: 校验未通过，错误编号 " + codes[title]}] if failed else [])
        report["files"].append(dict(item, tests=[dict(entry, results=[dict(attachments=[], retry=0)])]))
        records[key + ".json"] = dict(item, tests=[dict(entry, results=[result])])
    records["report.json"] = report
    buf = BytesIO()
    with ZipFile(buf, "w") as writer:
        for name, data in records.items():
            writer.writestr(name, json.dumps(data).encode())
    payload = "data:application/zip;base64," + b64encode(buf.getvalue()).decode()
    js = (base/"report.js").read_text("utf8")
    css = (base/"report.css").read_text("utf8")
    return (f"""<!doctype html><meta charset="UTF-8"><title>Playwright Report {token}</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; img-src data:; style-src 'unsafe-inline'; form-action 'none'">
<style>{css}</style><div id="root"></div><template id="playwrightReportBase64">{payload}</template>
<script type="module">{js}</script>""")


class Reader(session.Browser):
    """所有页面调用均限定在隔离浏览器原先的线程和同一离线报告。"""

    def _watch_routes(self, page, labels):
        """面板实测不经 Portal.perform，只读记录浏览器实际报告路由，不向模型提供验收信息。"""
        ids = {}
        for name, link in labels.items():
            if name in TITLES:
                fragment = link.get_attribute("href") or ""
                for identifier in parse_qs(fragment.removeprefix("#?")).get("testId", []):
                    ids[identifier] = name
        self.route_evidence = []

        def record(frame):
            """只保留已初始化合成报告的筛选状态和可见标题，未知地址不能作为证据。"""
            base, _, fragment = frame.url.partition("#")
            info = parse_qs(fragment.removeprefix("?"), keep_blank_values=True)
            title = [ids.get(k, "?") for k in info.get("testId", [])]
            if base != "https://report.invalid/" or frame != page.main_frame or not fragment.startswith("?"):
                title = ["?"]
            self.route_evidence.append((info.get("q") == ["s:failed"], title))

        page.on("framenavigated", record)

    def call(self, action="", stop=None):
        """每次调用等待原命令退出，超时的命令不再补发。"""
        job = Future()
        self.requests.put((job, action, stop, monotonic()+3), timeout=1)
        return job.result(timeout=5)

    def _handle(self, ctx, page, job, action, stop, until):
        """只允许原报告中的可见站内锚点，重新解析标签，不向页面注入操作脚本。"""
        try:
            if page.url == "about:blank" and not self.initialized:
                page.route("https://report.invalid/", lambda route: route.fulfill(content_type="text/html", body=self.fixture))
                self.page_failed = False
                page.on("pageerror", lambda _: setattr(self, "page_failed", True))
                page.goto("https://report.invalid/", wait_until="load")
                page.locator("a[href*='testId']").first.wait_for(timeout=2000)
                self.initialized = True
            if (self.page_failed or ctx.pages != [page] or page.is_closed() or page.url.split("#")[0] != "https://report.invalid/"
                    or page.title() != "Playwright Report " + self.token):
                raise DesktopError("报告页面已切换")
            labels = {}
            for element in page.locator("a[href^='#?']:visible").all():
                label = element.inner_text().strip()
                if (label in TITLES or re.fullmatch(r"(All|Passed|Failed|Flaky|Skipped)\s*\d", label)):
                    if label in labels:
                        raise DesktopError("报告中有同名链接")
                    labels[label] = element
            if not hasattr(self, "route_evidence"):
                self._watch_routes(page, labels)
            if action:
                route = input_focus.require_background(self.hwnd)
                if stop.is_set() or monotonic() >= until or action not in labels:
                    raise DesktopError("报告控件已变化")
                try:
                    labels[action].click(timeout=1000)
                    page.wait_for_timeout(180)
                finally:
                    input_focus.verify(route, input_focus.current(), self.hwnd)
            job.set_result((page.url, page.locator("body").inner_text(), list(labels)))
        except Exception as exc:
            job.set_exception(exc)


class Portal:
    """保留过滤路径和实际加载的错误码。只把已显示的测试内容交给模型。"""

    def __init__(self, host, codes):
        """在准备阶段完成加载并绑定身份。"""
        self.host, self.codes = host, codes
        self.hwnd = host.hwnd
        self.startup_activated = host.launched_active
        self.seen = []
        self.visited = []
        self.filtered = False
        self.filter_ok = True
        self.last = None

    def validate(self):
        """检查窗口和进程，排除外部同名浏览器。"""
        if (session.find(self.hwnd) is not self.host or self.host.closed.is_set()
                or foreground._target(self.hwnd)[0] != self.host.pid or self.host.token not in gui.GetWindowText(self.hwnd)):
            raise DesktopError("报告来源不符")

    def read(self):
        """从应用渲染的可见内容提取合成字段，禁止传出地址或未显示的数据。"""
        self.validate()
        url, body, labels = self.host.call()
        opened = [k for k in TITLES if k in body] if "testId=" in url else []
        # 从渲染结果提取，不用预置答案筛出读数。独立核对留在 verify。
        matches = re.findall(r"错误编号\s+(ER-[0-9]{5})\b", body)
        if len(matches) > 1 or len(opened) > 1:
            raise DesktopError("报告详情标题或错误编号不唯一")
        code = matches[0] if matches else ""
        return (labels, opened, code, "s%3Afailed" in url or "s:failed" in url)

    def observe(self):
        """当前锚点、筛选和已打开的错误详情共同作为下一步依据。"""
        self.last = self.read()
        labels, opened, code, filtered = self.last
        return {"actions": [{"id": name, "label": name} for name in labels],
                "筛选失败项": filtered, "当前详情": opened, "错误编号": code}

    def perform(self, action, value, stop):
        """按可见标签发起一次点击，入口和结果分别校验。"""
        if value or self.last != self.read() or action not in self.last[0]:
            raise DesktopError("报告动作已失效")
        self.host.call(action, stop)
        self.last = None
        labels, opened, code, filtered = self.read()
        if action in TITLES:
            self.visited.append(action)
            self.filter_ok &= self.filtered
            if opened == [action] and code:
                self.seen.append(action)
        else:
            self.filtered = filtered and set(labels).intersection(TITLES) == set(TITLES[:2])

    def verify(self):
        """重新读回末页，按实际打开过的失败详情顺序独立核对。"""
        _, opened, code, _ = self.read()
        return {"visited": self.visited.copy(), "seen": self.seen.copy(), "filtered": self.filter_ok,
                "current": bool(self.seen and self.seen[-1] in opened and self.codes[self.seen[-1]] == code),
                "codes": [self.codes[key] for key in self.seen], "extra": False}


@contextmanager
def fixture(channel="chrome"):
    """隔离浏览器通过离线拦截响应提供原版报告页面，不连接远程站点。"""
    codes = dict(zip(TITLES[:2], [f"ER-{10000+i*40000+randbelow(40000)}" for i in range(2)]))
    token = token_hex(8)
    host = Reader(channel, fixture_html=f"<title>Playwright Report {token}</title>")
    host.token, host.initialized = token, False
    host.start()
    try:
        if not host.ready.wait(34) or host.error or not host.hwnd:
            raise RuntimeError("没有打开隔离报告")
        host.fixture = html(token, codes)
        host.call()
        yield Portal(host, codes)
    finally:
        host.close()
        if host.thread.is_alive():
            raise RuntimeError("专用报告未关闭")
