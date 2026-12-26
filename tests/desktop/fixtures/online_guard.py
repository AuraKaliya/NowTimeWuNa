"""真实模型任务的本机出站边界。只核实授权和白名单，不发送图像、标题或控件内容。"""

from dataclasses import replace
import re

from nowtime.adapters.apps.browser import session as browsers
from nowtime.adapters.windows import foreground
from nowtime.core.observation import Control, DesktopError, Group, Screen, Snapshot, Source
from tests.actions.benchmark import library
from tests.apps.flows import live_blender_tasks as blender, live_file_tasks as files, live_web_tasks as web
from tests.desktop.fixtures.task_host import Host, TMP


_PEERS = {"WIN-07": "WIN-07", "COOP-01": "wrap", "COOP-02": "wrap", "COOP-03": "wrap"}
_WEB = {"WEB-01": (50004, "备注"), "WEB-02": (50020, "滚动测试页"),
        "WEB-03": (50015, "音量"), "WEB-04": (50000, "预览按钮")}
_LABELS = {(50002, "自动换行"), (50002, "显示行号"), (50004, "备注"),
           (50019, "编辑"), (50019, "预览"), (50008, "分类"), (50024, "分类"),
           (50024, "子项"), (50015, "缩放")}
_DENIED = "专用样本身份或授权无法确认，已阻止在线请求。"


def _require(ok):
    """拒绝原因不含路径、标题、标识符或观察内容。"""
    if not ok:
        raise DesktopError(_DENIED)


def _host(host, case):
    """每次重新验证子进程、管道和专用窗口的 PID、标题。"""
    _require(type(host) is Host and host.case == case and host.title == "NowTime 任务测试 " + case)
    return host.source()


class OnlineGuard:
    """每轮只接受对应任务原话和该轮刚创建的夹具。不能用任意已知句柄初始化。"""

    def __init__(self, task, a, b, session):
        """绑定本次授权，避免意外切换至同名或后续会话。"""
        self.case = task["id"]
        self.words = next((t["instruction"] for t in library()["tasks"] if t["id"] == self.case), None)
        _require(self.words and task["instruction"] == self.words)
        self.a, self.b = a, b
        self.session, self.source = session, session.source
        self.task = task

    def check_words(self, words):
        """核对即将出站的原话。会话结束清空 last_user 后也不能替换成其它内容。"""
        _require(type(words) is str and words == self.words)

    def _source(self):
        """按夹具类别验证当前真实窗口。不访问页面正文、插件管道或用户文档。"""
        case, a = self.case, self.a
        _require((self.b is not None) == (case in _PEERS))
        if case in _WEB:
            _require(type(a) is web.WebTask and a.case == case and not a.done.is_set())
            token = re.match(r"NowTime WEB ([0-9a-f]{16})\b", a.title)
            _require(token and foreground._target(a.hwnd) == (a.pid, a.title))
            browser = browsers.find(a.hwnd)
            if case == "WEB-04":
                _require(browser is None)
            else:
                _require(type(browser) is web._Observed and browser is a.read.__self__
                         and (browser.pid, browser.hwnd) == (a.pid, a.hwnd) and not browser.closed.is_set()
                         and browser.navigated_at < self.session.started
                         and f"<title>NowTime WEB {token[1]}</title>" in browser.fixture)
            return Source(a.hwnd, a.title, a.pid, case in ("WEB-02", "WEB-03"))
        if case in blender.CASES:
            _require(type(a) is blender.BlenderTask and a.case == case and not a.failed
                     and a.folder.parent == TMP and re.fullmatch(r"blend-task-[0-9a-f]{16}", a.folder.name)
                     and a.child.poll() is None and blender._belongs(a.child.pid, a.hwnd))
            pid, title = foreground._target(a.hwnd)
            _require(pid == a.child.pid and foreground.same_title(title, self.source.title))
            return Source(a.hwnd, self.source.title, pid, False)
        if case.startswith("FILE-"):
            _require(type(a) is files.FileTask and a.case_id == case and a.created
                     and a.path.parent == TMP and re.fullmatch(r"NowTimeExplorer-[0-9a-f]{16}", a.path.name))
            return a.source()
        src = _host(a, case)
        if self.b is not None:
            return replace(src, peers=(_host(self.b, _PEERS[case]),))
        if case == "COOP-04":
            return Source(monitor=313, interactive=True)
        return src

    def _check_snapshot(self, snap):
        """组和模拟显示器还需核实各内部来源，不以屏幕编号替代窗口所有权。"""
        src = self.source
        _require(self.session.owns(snap) and len(snap.controls) <= 256)
        if src.monitor:
            _require(type(snap) is Screen and len(snap.regions) == 1)
            client = snap.regions[0].client
            _require(type(client) is Snapshot and (client.hwnd, client.pid, client.title)
                     == (self.a.hwnd, self.a.pid, self.a.title) and client.controls == snap.controls)
        elif src.peers:
            _require(type(snap) is Group and snap.identities == tuple(
                (s.hwnd, s.pid, s.title) for s in (src, *src.peers)))
        else:
            _require(type(snap) is Snapshot)
            if self.case in _WEB:
                _require(snap.title == src.title)

    def check(self, frame):
        """每次出站前核对本轮原话、原来源以及仍在采样的最新现场，发生变化即拒绝。"""
        try:
            s = self.session
            _require(self.task["id"] == self.case and self.task["instruction"] == self.words
                     and s.last_user in ("", self.words) and not s.closed.is_set()
                     and s.options.autonomous and s.source == self.source == self._source())
            latest = s.feed.latest(max_age=1.5)
            _require(latest and frame and frame.version <= latest.version and frame.created <= latest.created)
            self._check_snapshot(frame.snapshot)
            if frame.snapshot is not latest.snapshot:
                self._check_snapshot(latest.snapshot)
        except Exception:
            raise DesktopError(_DENIED) from None

    def allow(self, node):
        """仅允许固定合成标签及对应角色。网页工具栏、参照输入和 Blender 界面文字均排除。"""
        if type(node) is not Control or type(node.name) is not str or type(node.role) is not int:
            return False
        pair = (node.role, node.name)
        if self.case in _WEB:
            return pair == _WEB[self.case]
        if self.case in blender.CASES:
            return False
        if self.case.startswith("FILE-"):
            return node.role in (50007, 50029) and node.name in ("样本", "样本.txt", "示例")
        if self.case == "WIN-09" and pair == (50020, "显示行号"):
            return True
        return pair in _LABELS
