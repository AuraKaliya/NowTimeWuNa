"""按已授权窗口身份装配操作端口，不从模型或页面文字读取应用路径。"""

import win32gui

from nowtime.adapters.apps.browser import controls as browser, session
from nowtime.adapters.apps.browser.discovery import WebSurface
from nowtime.adapters.apps.explorer import controls as explorer
from nowtime.adapters.apps.explorer.organize import FileSurface
from nowtime.adapters.windows import foreground, input_focus
from nowtime.adapters.windows.document import RichDocument, _units
from nowtime.adapters.windows.explore import DesktopSurface
from nowtime.core.observation import DesktopError


class DocumentSurface:
    """只接纳显式选择的空白写字板，按本次实际追加结果给出候选行。"""

    def __init__(self, snap):
        """核对窗口后持有原编辑器与受控文档状态。"""
        self.hwnd = snap.hwnd
        self.doc = RichDocument(self.hwnd, snap.pid)

    def validate(self):
        """用户编辑文档或移动插入点后放弃旧操作。"""
        input_focus.require_background(self.hwnd)
        self.doc.validate()

    def observe(self):
        """只允许公开本轮写入并经回读核实的正文。"""
        state = self.doc.state
        lines = state.text.splitlines()
        pos = 0
        selected = ""
        for line in lines:
            if (pos, pos + _units(line)) == (state.start, state.end):
                selected = line
            pos += _units(line) + 1
        return {"lines": lines, "selected": selected,
                "actions": [{"id": "append", "label": "在末尾追加一行（value），不可重复"},
                            {"id": "select", "label": "选中已有的完整行（value）"}]}

    def authorize(self, key, value):
        """限制单行纯文本，禁止进入指令或凭证。"""
        if (key not in ("append", "select") or not value or not value.isprintable()
                or foreground._FORBIDDEN_TEXT.search(value)):
            raise ValueError("仅可追加原话或已核实的单行读数。")

    def perform(self, key, value, stop):
        """使用同一份文档完成操作。"""
        self.authorize(key, value)
        self.doc.perform(key, value, stop)


def workspace_target(source):
    """配对和实际提交前使用同一项专用宿主排除规则。"""
    return not (session.find(source.hwnd) or browser.is_browser(source) or explorer.explorer(source)
                or win32gui.GetClassName(source.hwnd).lower() in ("wordpadclass", "#32770", "mozillawindowclass"))


def bind(snapshot, words, stop):
    """先判定专用宿主，绝不把不受支持的浏览器、文件或专业应用降级为普通控件。"""
    if getattr(stop, "workspace", None) is not None:
        if (hasattr(snapshot, "clients") or snapshot.capabilities or stop.options.canvas
                or not workspace_target(snapshot)):
            raise DesktopError("工作桌面仅支持普通单窗口和视觉探索，不连接专用端口。")
    if getattr(getattr(stop, "options", None), "canvas", False) and "画布" in words:
        from nowtime.adapters.windows.canvas import Canvas
        if (hasattr(snapshot, "clients") or snapshot.capabilities or browser.is_browser(snapshot)
                or session.find(snapshot.hwnd) or explorer.explorer(snapshot)):
            raise DesktopError("画布操作只适用于单独授权的普通自绘窗口。")
        return {"画布": Canvas(snapshot, words, stop)}
    from nowtime.application.actions.object_surface import ObjectSurface, planned_command
    if (not hasattr(snapshot, "clients") and snapshot.capabilities
            and (command := planned_command(words)) is not None):
        from nowtime.application.ports.registry import resolve
        return {"专业对象": ObjectSurface(snapshot, command, resolve("actions").objects)}
    ports = {}
    for win in getattr(snapshot, "clients", (snapshot,)):
        if not win.hwnd or foreground._target(win.hwnd) != (win.pid, win.title):
            raise DesktopError("共享窗口已改变，请重新选择。")
        if session.find(win.hwnd) or browser.is_browser(win):
            name, port = "网页", WebSurface(win, words, stop)
        elif explorer.explorer(win):
            name, port = "文件", FileSurface(win, words, stop)
        elif win32gui.GetClassName(win.hwnd).lower() == "wordpadclass":
            name, port = "写字板", DocumentSurface(win)
        elif win.capabilities:
            raise DesktopError("请单独选中专业软件并使用已授权的命令。")
        elif getattr(getattr(stop, "options", None), "visual_explore", False) and getattr(stop, "visual_goal", None):
            from nowtime.adapters.windows.visual_surface import VisualSurface
            name, port = "视觉", VisualSurface(win, stop.visual_goal, stop)
        else:
            # 普通单窗才需要单独提取控件意图，不允许绕开专用宿主或合并多窗授权。
            intent = None
            interpret = getattr(stop, "interpret_desktop", None)
            if not hasattr(snapshot, "clients") and interpret is not None:
                intent = interpret()
                if intent is None:
                    raise DesktopError("尚未核实当前窗口的操作范围。")
            name, port = "窗口", DesktopSurface(win, words, stop=stop, intent=intent)
        if name in ports:
            raise DesktopError("同类窗口不唯一，请为这轮探索各选一个窗口。")
        ports[name] = port
    return ports
