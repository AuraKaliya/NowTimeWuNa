"""独立浏览器后台操作。"""

from nowtime.application.ports.actions import Match
from nowtime.adapters.apps.browser import controls
from nowtime.adapters.windows import displays
from nowtime.adapters.windows.handler import WindowHandler


class BrowserHandler(WindowHandler):
    """网页只走独立浏览器的控件复核与页面线程。"""

    def capabilities(self):
        """只对已核实的网页控件声明操作。"""
        return ("click", "type")

    def match(self, request, snapshot):
        """在通用输入前认领浏览器目标。"""
        if not request.autonomous:
            return Match.MISS
        window, _ = displays.bind(snapshot, request.plan.action)
        return Match.OWNED if controls.is_browser(window) else Match.MISS
