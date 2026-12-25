"""可独立安装的 Blender 插件。仅在用户选定一个视口后提供有限的本机协作。"""

bl_info = {
    "name": "NowTime · 视口协作",
    "author": "NowTime",
    "version": (0, 2, 0),
    "blender": (5, 0, 0),
    "location": "3D View > Sidebar > NowTime",
    "category": "3D View",
}

import ctypes as c
import json
import mmap
import os
import secrets
from contextlib import contextmanager
from time import perf_counter

_SIZE = 4096
_host = None
_classes = ()


def _api(dll, name, result, *arguments):
    """给 Windows 的指针大小参数设置完整类型。"""
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, arguments
    return fn


def _active():
    """只取前台窗口身份，不读取窗口内容。"""
    return _api(c.windll.user32, "GetForegroundWindow", c.c_void_p)()


def _belongs(hwnd):
    """只允许 Blender 自己的窗口。"""
    pid = c.c_ulong()
    c.windll.user32.GetWindowThreadProcessId(c.c_void_p(hwnd), c.byref(pid))
    return pid.value == os.getpid()


class Channel:
    """仅本地会话、固定容量、固定协议，互斥区内只交换数据或设置一项布尔值。"""

    def __init__(self, pid, hwnd, *, create=False):
        """客户端只打开已存在的共享区，禁止为未授权窗口创建服务。"""
        name = f"Local\\NowTime.Blender.1.{pid}.{hwnd}"
        sys = c.windll.kernel32
        self.handle = None
        self.memory = None
        self.release = _api(sys, "CloseHandle", c.c_int, c.c_void_p)
        exists = _api(sys, "OpenFileMappingW", c.c_void_p, c.c_ulong, c.c_int, c.c_wchar_p)(4, 0, name)
        try:
            if bool(exists) == create:
                raise OSError("协作区不可用")
            self.memory = mmap.mmap(-1, _SIZE, tagname=name)
            self.handle = _api(sys, "CreateMutexW", c.c_void_p, c.c_void_p, c.c_int, c.c_wchar_p)(
                None, False, name + ".lock")
            if not self.handle:
                raise OSError("协作锁不可用")
        except Exception:
            self.close()
            raise
        finally:
            if exists:
                self.release(exists)

    @contextmanager
    def locked(self, timeout=0):
        """观察线程和 Blender 主线程都不无限等待对方。"""
        sys = c.windll.kernel32
        code = _api(sys, "WaitForSingleObject", c.c_ulong, c.c_void_p, c.c_ulong)(self.handle, timeout)
        if code not in (0, 128):
            raise TimeoutError("协作区正忙")
        try:
            if code == 128:
                self.write({})
                raise OSError("协作进程已退出")
            yield self
        finally:
            _api(sys, "ReleaseMutex", c.c_int, c.c_void_p)(self.handle)

    def read(self):
        """仅接受小型 JSON 对象，不反序列化可执行类型。"""
        raw = self.memory[:].partition(b"\x00")[0]
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, value):
        """覆盖整个分区以清除上一个请求。"""
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("ascii")
        if len(data) >= _SIZE:
            raise ValueError("协作摘要过长")
        self.memory[:] = data.ljust(_SIZE, b"\x00")

    def close(self):
        """释放本端占用的句柄。"""
        if self.memory:
            self.memory.close()
            self.memory = None
        if self.handle:
            self.release(self.handle)
            self.handle = None


class Viewport:
    """在 Blender 主线程内保存场景、区域和用户授予的能力。"""

    def __init__(self, window, area, hwnd, writable, *, render_check=False):
        """只授权这一个区域，切换工程或工作区后失效。"""
        self.window, self.area, self.hwnd = window, area, hwnd
        import bpy
        self.version = list(bpy.app.version[:2])
        self.writable = writable
        self.render_check = render_check and not writable
        self.identity = secrets.token_hex(12)
        self.scene = window.scene.session_uid
        self.screen = window.screen.as_pointer()
        self.space = area.spaces.active.as_pointer()
        self.revision = 0
        self.last = None
        self.ack = None
        self.previous = None
        self.channel = Channel(os.getpid(), hwnd, create=True)

    def sample(self):
        """不读取对象名字、路径、模型几何或截图。编辑模式只作为协作迹象。"""
        w, a = self.window, self.area
        if (w.scene.session_uid != self.scene or w.screen.as_pointer() != self.screen
                or a.type != "VIEW_3D" or a.spaces.active.as_pointer() != self.space
                or a not in list(w.screen.areas)):
            raise ValueError("视口已变化")
        active = w.view_layer.objects.active
        overlay = a.spaces.active.overlay
        render = None
        if self.render_check:
            # 只读取固定数量的场景属性，不遍历几何或获取相机名称与输出路径。
            scene, settings = w.scene, w.scene.render
            render = dict(camera=scene.camera is not None, x=settings.resolution_x, y=settings.resolution_y,
                          percent=settings.resolution_percentage, start=scene.frame_start,
                          end=scene.frame_end, step=scene.frame_step)
        state = (active.session_uid if active else 0, active.mode if active else "NONE",
                 len(w.scene.objects), bool(overlay.show_stats), bool(overlay.show_overlays), render)
        if state != self.last:
            self.last = state
            self.revision += 1
        return overlay

    def tick(self):
        """先对照用户当前状态，只有仍匹配且尚未过期的请求可以修改统计开关。"""
        with self.channel.locked() as channel:
            request = channel.read().get("request")
            overlay = self.sample()
            if isinstance(request, dict) and request.get("id") != self.previous:
                self.apply(request, overlay)
                self.sample()
            _, mode, count, stats, overlays, render = self.last
            channel.write(dict(identity=self.identity, revision=self.revision, at=perf_counter(), mode=mode,
                               count=count, stats=stats, overlays=overlays, writable=self.writable,
                               render=render, ack=self.ack, version=self.version))

    def apply(self, request, overlay):
        """不接收脚本、路径或任意属性。固定操作无需改变活动物体、模式或选区。"""
        key = request.get("id")
        deadline = request.get("until")
        wanted = request.get("stats")
        if not isinstance(key, str) or len(key) != 32:
            return
        self.previous = key
        self.ack = [key, False]
        if (not self.writable or request.get("identity") != self.identity
                or request.get("revision") != self.revision or type(wanted) is not bool
                or not overlay.show_overlays or type(deadline) is not float
                or not 0 < deadline - perf_counter() <= 1.0):
            return
        foreground = _active()
        if not foreground or _belongs(foreground) or not _belongs(self.hwnd):
            return
        overlay.show_stats = wanted
        self.area.tag_redraw()
        self.ack = [key, bool(overlay.show_stats) == wanted]

    def close(self):
        """取消还未受理的请求，关闭后不保留工程引用。"""
        try:
            with self.channel.locked() as channel:
                channel.write({})
        except OSError:
            pass
        self.channel.close()


def _stop(*_):
    """关闭连接，加载其它工程时绝不沿用许可。"""
    global _host
    if _host:
        _host.close()
        _host = None


def _refresh():
    """使用宿主定时器，不让外部线程访问 bpy。"""
    if not _host:
        return None
    try:
        if not _belongs(_host.hwnd):
            raise ValueError("窗口已关闭")
        _host.tick()
    except TimeoutError:
        pass
    except (OSError, ReferenceError, ValueError, RuntimeError, AttributeError):
        _stop()
        return None
    return 0.1


def register():
    """由 Blender 的插件管理器加载，初始状态关闭。"""
    import bpy
    global _classes

    class NOWTIME_OT_view(bpy.types.Operator):
        bl_idname = "nowtime.viewport"
        bl_label = "视口协作"
        mode: bpy.props.EnumProperty(items=[("READ", "只读", ""), ("CHECK", "只读检查渲染设置", ""),
                                           ("STATS", "视口统计", ""), ("OFF", "关闭", "")])

        def execute(self, context):
            """必须从用户选定的 3D 视口启动。"""
            global _host
            _stop()
            if self.mode == "OFF":
                return {"FINISHED"}
            if os.name != "nt" or not context.area or context.area.type != "VIEW_3D":
                self.report({"ERROR"}, "请在 Windows 的 3D 视口中启动")
                return {"CANCELLED"}
            hwnd = _active()
            if not hwnd or not _belongs(hwnd) or len(context.window_manager.windows) != 1:
                self.report({"ERROR"}, "请只保留一个 Blender 主窗口后开启协作")
                return {"CANCELLED"}
            try:
                _host = Viewport(context.window, context.area, hwnd, self.mode == "STATS",
                                 render_check=self.mode == "CHECK")
                _host.tick()
                if not bpy.app.timers.is_registered(_refresh):
                    bpy.app.timers.register(_refresh)
            except (OSError, ValueError, ReferenceError, RuntimeError):
                _stop()
                self.report({"ERROR"}, "无法建立本机视口协作")
                return {"CANCELLED"}
            return {"FINISHED"}

    class NOWTIME_PT_view(bpy.types.Panel):
        bl_label = "视口协作"
        bl_idname = "NOWTIME_PT_view"
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = "NowTime"

        def draw(self, context):
            """展示共享对象、范围以及立即停止入口。"""
            ui = self.layout
            if _host:
                ui.label(text="已共享模式、物体数与统计开关")
                if _host.render_check:
                    ui.label(text="含相机是否已指定、尺寸与帧范围")
                ui.label(text="允许后台切换统计" if _host.writable else "只读")
                ui.operator("nowtime.viewport", text="停止共享").mode = "OFF"
            else:
                ui.label(text="本机共享模式、物体数与统计开关")
                ui.operator("nowtime.viewport", text="只读共享当前视口").mode = "READ"
                ui.operator("nowtime.viewport", text="共享并允许后台切换统计").mode = "STATS"
                ui.separator()
                ui.label(text="附加相机是否已指定、尺寸与帧范围")
                ui.operator("nowtime.viewport", text="只读共享视口与渲染设置").mode = "CHECK"

    _classes = (NOWTIME_OT_view, NOWTIME_PT_view)
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_pre.append(bpy.app.handlers.persistent(_stop))


def unregister():
    """移除定时器、加载回调和面板。"""
    import bpy
    _stop()
    if bpy.app.timers.is_registered(_refresh):
        bpy.app.timers.unregister(_refresh)
    if _stop in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_stop)
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
