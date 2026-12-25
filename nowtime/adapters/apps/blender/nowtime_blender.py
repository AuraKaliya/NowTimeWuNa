"""可独立安装的 Blender 插件。仅在用户选定一个视口后提供有限的本机协作。"""

bl_info = {
    "name": "NowTime · 视口协作",
    "author": "NowTime",
    "version": (0, 3, 0),
    "blender": (5, 0, 0),
    "location": "3D View > Sidebar > NowTime",
    "category": "3D View",
}

import ctypes as c
import json
import math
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


def geometry(spec):
    """只接受有界的固定几何，返回顶点和朝外的面。插件和主程序各校验一次。"""
    if not isinstance(spec, dict):
        raise ValueError("参数无效")
    shape = spec.get("shape")
    fields = {"cylinder": {"radius", "height", "segments"}, "cube": {"size"}, "sphere": {"radius"}}
    if not isinstance(shape, str) or shape not in fields or set(spec) != {"shape"} | fields[shape]:
        raise ValueError("未知几何参数")
    for key in fields[shape]:
        number = spec[key]
        if type(number) not in (int, float) or not 0.000001 <= number <= 100000:
            raise ValueError("尺寸必须在 0.000001 到 100000 之间")
    if shape == "cube":
        half = spec["size"] / 2
        points = [(x * half, y * half, z * half) for z in (-1, 1)
                  for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        return points, [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    n = spec.get("segments", 32)
    if type(n) is not int or not 3 <= n <= 128:
        raise ValueError("圆柱体的顶点数须为 3 到 128 的整数")
    radius = spec["radius"]
    if shape == "cylinder":
        rings = [(radius, spec["height"] * sign / 2) for sign in (-1, 1)]
    else:
        rings = [(radius * math.sin(i * math.pi / 16), -radius * math.cos(i * math.pi / 16))
                 for i in range(1, 16)]
    points = [(r * math.cos(math.tau * i / n), r * math.sin(math.tau * i / n), z)
              for r, z in rings for i in range(n)]
    faces = []
    for row in range(len(rings) - 1):
        for i in range(n):
            a, b = row * n + i, row * n + (i + 1) % n
            faces.append((a, b, b + n, a + n))
    if shape == "cylinder":
        faces += [tuple(reversed(range(n))), tuple(range(n, n * 2))]
    else:
        pole = len(points)
        points += [(0, 0, -radius), (0, 0, radius)]
        for i in range(n):
            j = (i + 1) % n
            faces += [(pole, j, i), (pole + 1, pole - n + i, pole - n + j)]
    return points, faces


def matches(obj, spec, position):
    """核对目标物体的局部坐标、拓扑和位置，使用网格实际存储精度。"""
    points, faces = geometry(spec)
    mesh = obj.data
    if len(mesh.vertices) != len(points) or len(mesh.polygons) != len(faces):
        return False

    def same(a, b):
        """允许 Blender 单精度浮点舍入。"""
        return all(math.isclose(x, y, rel_tol=2e-6, abs_tol=1e-10) for x, y in zip(a, b, strict=True))

    return (same(obj.location, position) and same(obj.scale, (1, 1, 1))
            and same(obj.rotation_euler, (0, 0, 0))
            and all(same(v.co, p) for v, p in zip(mesh.vertices, points))
            and all(tuple(p.vertices) == face for p, face in zip(mesh.polygons, faces)))


def add_mesh(data, window, spec, position):
    """通过数据接口创建未选中的独立物体，不切换模式、不保存文件。失败只回收本次新建数据。"""
    points, faces = geometry(spec)
    scene, layer = window.scene, window.view_layer
    active = layer.objects.active
    if active and active.mode != "OBJECT":
        raise ValueError("用户正在编辑")
    name = {"cylinder": "Cylinder", "cube": "Cube", "sphere": "Sphere"}[spec["shape"]]
    mesh = data.meshes.new(name)
    obj = None
    try:
        mesh.from_pydata(points, [], faces)
        if mesh.validate():
            raise ValueError("网格无效")
        mesh.update()
        obj = data.objects.new(name, mesh)
        obj.location = position
        scene.collection.objects.link(obj)
        layer.update()
        if (scene.objects.get(obj.name) != obj or obj.data != mesh or layer.objects.active != active
                or obj.select_get(view_layer=layer) or not matches(obj, spec, position)):
            raise ValueError("新增物体未通过核实")
        return obj
    except Exception:
        if obj is not None:
            data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0:
            data.meshes.remove(mesh)
        raise


class Viewport:
    """在 Blender 主线程内保存场景、区域和用户授予的能力。"""

    def __init__(self, window, area, hwnd, writable, *, render_check=False, modeling=False):
        """只授权这一个区域，切换工程或工作区后失效。"""
        self.window, self.area, self.hwnd = window, area, hwnd
        import bpy
        self.version = list(bpy.app.version[:2])
        self.writable = writable
        self.render_check = render_check and not writable and not modeling
        self.modeling = modeling and not writable and self.version[0] == 5
        self.created = None
        self.pending = None
        self.result = None
        self.last_mesh = None
        self.view_layer = window.view_layer.as_pointer()
        self.identity = secrets.token_hex(12)
        self.scene = window.scene.session_uid
        self.screen = window.screen.as_pointer()
        self.space = area.spaces.active.as_pointer()
        self.revision = 0
        self.last = None
        self.ack = None
        self.previous = None
        self.channel = Channel(os.getpid(), hwnd, create=True)

    def verify_mesh(self):
        """仅回查本次新增物体的原引用和网格。其它同名物体不能顶替它。"""
        if not self.result or not self.last_mesh:
            return False
        obj, data, point = self.last_mesh
        try:
            return (obj.session_uid == self.result["uid"] and obj.mode == "OBJECT"
                    and obj.data == data and not obj.modifiers and not obj.parent
                    and not obj.constraints and not data.shape_keys
                    and self.window.scene.collection.objects.get(obj.name) == obj
                    and matches(obj, self.result["mesh"], point))
        except (ReferenceError, RuntimeError, AttributeError, ValueError):
            return False

    def sample(self):
        """仅建模授权核对本次新增网格，不向客户端发送名称、路径、位置或原网格。"""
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
        model = None
        if self.modeling:
            layer = w.view_layer
            if layer.as_pointer() != self.view_layer:
                raise ValueError("视图层已改变")
            units = w.scene.unit_settings
            scale = units.scale_length if units.system == "METRIC" else None
            position = tuple(w.scene.cursor.location)
            idle = (not w.modal_operators and not a.spaces.active.local_view and
                    (not active or active.mode == "OBJECT") and not w.scene.library)
            if self.result:
                self.result["current"] = bool(idle and self.verify_mesh())
            model = (idle, scale, position, w.scene.collection.session_uid,
                     self.result["current"] if self.result else None)
        state = (active.session_uid if active else 0, active.mode if active else "NONE",
                 len(w.scene.objects), bool(overlay.show_stats), bool(overlay.show_overlays), render, model)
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
            _, mode, count, stats, overlays, render, model = self.last
            channel.write(dict(identity=self.identity, revision=self.revision, at=perf_counter(), mode=mode,
                               count=count, stats=stats, overlays=overlays, writable=self.writable,
                               render=render, ack=self.ack, version=self.version, modeling=self.modeling,
                               ready=bool(model and model[0]), scale=model[1] if model else None,
                               result=self.result))

    def apply(self, request, overlay):
        """不接收脚本、路径或任意属性。固定操作无需改变活动物体、模式或选区。"""
        key = request.get("id")
        deadline = request.get("until")
        wanted = request.get("stats")
        if not isinstance(key, str) or len(key) != 32:
            return
        self.previous = key
        self.ack = [key, False]
        if (request.get("identity") != self.identity or type(request.get("revision")) is not int
                or request.get("revision") != self.revision or type(deadline) is not float
                or not 0 < deadline - perf_counter() <= 1.0):
            return
        foreground = _active()
        if not foreground or _belongs(foreground) or not _belongs(self.hwnd):
            return
        if self.modeling:
            if set(request) != {"id", "identity", "revision", "until", "mesh"} or not self.last[-1][0]:
                return
            import bpy
            spec = request["mesh"]
            try:
                geometry(spec)
                self.pending = (spec, self.last[-1][2], deadline)
                self.created = None
                with bpy.context.temp_override(window=self.window, area=self.area):
                    status = bpy.ops.nowtime.create_mesh("EXEC_DEFAULT", True)
                if "FINISHED" in status and self.created is not None:
                    self.last_mesh = (self.created, self.created.data, self.last[-1][2])
                    self.result = dict(id=key, uid=self.created.session_uid, mesh=spec)
                    self.ack = [key, True]
                    self.area.tag_redraw()
            except (ValueError, RuntimeError, TypeError, ReferenceError):
                return
            finally:
                self.pending = self.created = None
            return
        if (not self.writable or not overlay.show_overlays or type(wanted) is not bool
                or set(request) != {"id", "identity", "revision", "until", "stats"}):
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

    class NOWTIME_OT_create_mesh(bpy.types.Operator):
        bl_idname = "nowtime.create_mesh"
        bl_label = "乌娜添加基础物体"
        bl_options = {"UNDO", "INTERNAL"}

        def execute(self, context):
            """主线程最后核对一次授权，单次创建进入 Blender 撤销栈。"""
            host = _host
            if not host or not host.modeling or not host.pending or host.window != context.window:
                return {"CANCELLED"}
            spec, position, deadline = host.pending
            host.pending = None
            revision = host.revision
            host.sample()
            active = _active()
            if (not active or _belongs(active) or not _belongs(host.hwnd) or host.revision != revision
                    or not host.last[-1][0] or perf_counter() >= deadline or len(context.window_manager.windows) != 1):
                return {"CANCELLED"}
            host.created = add_mesh(bpy.data, host.window, spec, position)
            return {"FINISHED"}

    class NOWTIME_OT_view(bpy.types.Operator):
        bl_idname = "nowtime.viewport"
        bl_label = "视口协作"
        mode: bpy.props.EnumProperty(items=[("READ", "只读", ""), ("CHECK", "只读检查渲染设置", ""),
                                           ("STATS", "视口统计", ""), ("MESH", "新增基础物体", ""),
                                           ("OFF", "关闭", "")])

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
                                 render_check=self.mode == "CHECK", modeling=self.mode == "MESH")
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
                if _host.modeling:
                    ui.label(text="允许在 3D 游标处新增基础物体")
                else:
                    ui.label(text="允许后台切换统计" if _host.writable else "只读")
                ui.operator("nowtime.viewport", text="停止共享").mode = "OFF"
            else:
                ui.label(text="本机共享模式、物体数与统计开关")
                ui.operator("nowtime.viewport", text="只读共享当前视口").mode = "READ"
                ui.operator("nowtime.viewport", text="共享并允许后台切换统计").mode = "STATS"
                ui.separator()
                ui.label(text="仅物体模式，添加到场景根集合")
                ui.label(text="同一登录会话的本地程序可请求新增")
                ui.operator("nowtime.viewport", text="共享并允许新增基础物体").mode = "MESH"
                ui.separator()
                ui.label(text="附加相机是否已指定、尺寸与帧范围")
                ui.operator("nowtime.viewport", text="只读共享视口与渲染设置").mode = "CHECK"

    _classes = (NOWTIME_OT_create_mesh, NOWTIME_OT_view, NOWTIME_PT_view)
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
