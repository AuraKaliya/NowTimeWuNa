"""独立浏览器后台操作。"""

import re

import pywintypes

from nowtime.application.ports.actions import Match
from nowtime.adapters.apps.browser import controls, semantic, session
from nowtime.adapters.apps.browser.knowledge import PACK
from nowtime.adapters.windows import displays
from nowtime.adapters.windows.handler import WindowHandler
from nowtime.core.observation import Capability, DesktopError


class BrowserHandler(WindowHandler):
    """网页只走独立浏览器的控件复核与页面线程。"""

    supports_early_scroll = True
    parse_final = None  # 控件短句共用通用解析器，实际执行仍由浏览器优先认领。
    prepare_semantic = staticmethod(semantic.prepare_semantic)

    @staticmethod
    def semantic_tools(snapshot):
        """仅在当前会话绑定的独立页面公布拖动，普通滑块只提供设值。"""
        if any(cap.provider == BrowserChecklist.name for cap in getattr(snapshot, "capabilities", ())):
            return {50015: ["drag_slider", "set_range"]}
        return {}

    def capabilities(self):
        """只对已核实的网页控件声明操作。"""
        return ("click", "type", "hover", "key", "set_checked", "set_range", "drag", "scroll", "hscroll")

    def match(self, request, snapshot):
        """在通用输入前认领浏览器目标。"""
        if not request.autonomous:
            return Match.MISS
        window, _ = displays.bind(snapshot, request.plan.action)
        if not controls.is_browser(window):
            return Match.MISS
        action = request.plan.action
        if ((action["type"] == "key" and "id" not in action)
                or (action["type"] in ("scroll", "hscroll") and "id" in action)):
            return Match.BLOCKED
        return Match.OWNED


class BrowserChecklist:
    """只统计独立协作窗口中当前可见的复选框，不附加到个人浏览器。"""

    name = "协作浏览器"
    knowledge = PACK
    teaching = "checkbox"
    reusable = ("app_browser_checklist",)
    commands = {"app_browser_checklist": "检查协作窗口勾选状态"}

    def live_summary(self, cap, words):
        """只对已观察到的项目做计数，未覆盖的内容保持未知。"""
        if self.knowledge.select(cap, words) or "选了" in words or "选中" in words:
            return cap.state
        return ""

    def early_scroll(self, words):
        """提前动作限用户独立说出的单格导航；其它要求原样交给正常理解流程。"""
        if re.search(r"不|等等|暂停|停下|停止|取消|别|如果|要是|假如|怎么|如何|怎样|教我|[？?]", words):
            return None
        part = re.match(r"^(.{1,28}?)[，,。 ]*(?:然后再?|接着|随后)\s*(?=\S{2})", words)
        if part:
            for step in (-1, 1):
                if semantic._matches_words(None, {"type": "page_scroll", "steps": step}, part[1]):
                    return part[0], step

    def prepare_scroll(self, snap, steps):
        """定位独立页面的渲染区，不允许提供外部坐标。"""
        return semantic.prepare_semantic(snap, {"type": "page_scroll", "steps": steps})

    def command(self, text):
        """仅接受明确要求查询的本机短句。"""
        if text.strip().rstrip("。！!") == self.commands["app_browser_checklist"]:
            return "app_browser_checklist"
        return None

    def inspect(self, snapshot):
        """使用已有授权观察，不额外查询网页内容或读取输入框。"""
        try:
            browser = session.find(snapshot.hwnd)
        except pywintypes.error:
            return None
        if (not browser or browser.closed.is_set() or browser.stalled or not browser.ready.is_set()
                or (browser.hwnd, browser.pid) != (snapshot.hwnd, snapshot.pid)):
            return None
        items = [(n.runtime_id, n.checked) for n in snapshot.controls if n.role == 50002]
        yes = sum(value is True for _, value in items)
        no = sum(value is False for _, value in items)
        state = f"当前观察到 {len(items)} 个复选框，已勾选 {yes} 个，未勾选 {no} 个，状态未知 {len(items)-yes-no} 个。"
        return Capability(self.name, str(id(browser)), hash(tuple(items)), state, tuple(self.commands),
                          version=(1, 0))

    def apply(self, snapshot, capability, command, context):
        """只报告已重绑的观察结果，连接关闭或目标改变时不作猜测。"""
        if command not in self.commands or context.is_set() or self.inspect(snapshot) != capability:
            raise DesktopError("协作网页已变化，请重新核对。")
        return context.accepted(capability.state, verified=True)
