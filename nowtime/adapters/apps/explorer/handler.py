"""资源管理器指令、拖放和文件结果核验。"""

from nowtime.application.ports.actions import Match
from nowtime.adapters.apps.explorer import controls, file_tasks
from nowtime.adapters.windows import displays
from nowtime.adapters.windows.handler import WindowHandler
from nowtime.core.observation import Takeover
from nowtime.core.operations import FILES


class ExplorerHandler(WindowHandler):
    """独立处理文件任务和资源管理器中的选中动作。"""

    parse_final = staticmethod(file_tasks.direct_plan)
    convert = staticmethod(file_tasks.from_drag)

    def capabilities(self):
        """声明资源管理器的后台动作。"""
        return FILES + ("click", "select")

    def match(self, request, snapshot):
        """拒绝把文件目标转交前台鼠标或普通控件。"""
        if request.plan.action["type"] in FILES:
            return Match.OWNED if request.autonomous else Match.BLOCKED
        if request.autonomous:
            window, _ = displays.bind(snapshot, request.plan.action)
            if controls.explorer(window):
                return Match.OWNED
        return Match.MISS

    def bind(self, request, snapshot):
        """跨帧重新定位相同文件来源与目标。"""
        if request.plan.action["type"] in ("click", "select"):
            return super().bind(request, snapshot)
        old = request.plan.snapshot
        if request.autonomous and snapshot.activity:
            blocked = {
                (win.hwnd, win.pid) for win, _ in file_tasks.endpoints(old, request.plan.action)
                if snapshot.activity.blocks(win.hwnd, old.created)
                or (old.activity and old.activity.blocks(win.hwnd, old.created))
            }
            if blocked:
                raise Takeover("文件来源或目标窗口可能正被使用，已让出相关操作。", windows=blocked)
        return file_tasks.rebind(request.plan, snapshot)

    def execute(self, request, context):
        """目录导航和移动须回读对象，拒绝把文档交给可能激活的新应用。"""
        if request.plan.action["type"] in ("click", "select"):
            return super().execute(request, context)
        from nowtime.adapters.apps.explorer import files

        message, verified = files.execute(request.plan, context, with_evidence=True)
        return context.accepted(message, verified=verified)
