"""可独立安装的 Blender 插件。仅在用户选定一个视口后提供有限的本机协作。"""

bl_info = {
    "name": "NowTime · 视口协作",
    "author": "NowTime",
    "version": (0, 7, 0),
    "blender": (5, 0, 0),
    "location": "3D View > Sidebar > NowTime",
    "category": "3D View",
}

from array import array
import ctypes as c
import json
import math
import mmap
import os
import secrets
from contextlib import contextmanager
from ctypes import wintypes as w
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


class _Routing(c.Structure):
    """独立安装的插件不能依赖客户端进程。只读取 GUI 线程中的窗口归属。"""

    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND),
                ("capture", w.HWND), ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND), ("rect", w.RECT)]


def _background(hwnd):
    """主线程落笔前复核前台、焦点、捕获、菜单、移动窗口和插入符。状态不明时让出。"""
    route = _Routing()
    route.size = c.sizeof(route)
    inspect = _api(c.windll.user32, "GetGUIThreadInfo", w.BOOL, w.DWORD, c.POINTER(_Routing))
    front = _active()
    if not front or not _belongs(hwnd) or not inspect(0, c.byref(route)) or route.active != front:
        return False
    owners = (front, route.focus, route.capture, route.menu, route.move, route.caret)
    return not any(owner and _belongs(owner) for owner in owners) and _active() == front


class Channel:
    """以固定容量的互斥区交换一份视口快照和单次操作请求，仅限本地会话。"""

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


def example_geometry(obj):
    """从用户点选示范的标准网格反推尺寸，顶点、面、边都要与基础几何相符。"""
    if (not obj or obj.type != "MESH" or obj.mode != "OBJECT" or obj.modifiers or obj.parent
            or obj.constraints or obj.data.shape_keys or tuple(obj.scale) != (1, 1, 1)
            or tuple(obj.rotation_euler) != (0, 0, 0) or obj.rotation_mode != "XYZ"
            or obj.animation_data or obj.library):
        raise ValueError("只支持未变换的本地基础网格")
    mesh = obj.data
    n = len(mesh.vertices)
    if n < 6 or n > 482 or len(mesh.polygons) > 512 or len(mesh.edges) > 1000:
        raise ValueError("几何超出可示范范围")
    coords = [tuple(v.co) for v in mesh.vertices]
    if not all(math.isfinite(x) for point in coords for x in point):
        raise ValueError("网格坐标异常")
    height = 2 * max(abs(z) for _, _, z in coords)
    radius = max(math.hypot(x, y) for x, y, _ in coords)
    phase = 0.
    if _cube(obj):
        spec = dict(shape="cube", size=height)
    elif n == 482:
        spec = dict(shape="sphere", radius=radius)
        phase = math.atan2(*max(coords, key=lambda v: math.hypot(*v[:2]))[1::-1])
    elif n % 2 == 0 and n <= 256:
        spec = dict(shape="cylinder", segments=n//2, height=height, radius=radius)
        phase = math.atan2(coords[0][1], coords[0][0])
    else:
        raise ValueError("只支持标准基础几何体")
    points, faces = geometry(spec)
    if len(points) != n or len(faces) != len(mesh.polygons):
        raise ValueError("面数不匹配")
    # 将任意顶点顺序映射至标准几何，允许用户原始网格绕中心轴的起始角不同。
    sx, sy = math.cos(phase), math.sin(phase)
    scale = height if spec["shape"] == "cube" else radius
    if not height or not scale:
        raise ValueError("几何尺寸无效")
    expected = [(x/scale, y/scale, z/height) for x,y,z in points]
    mapping = []
    for x, y, z in coords:
        point = ((x*sx+y*sy)/scale, (y*sx-x*sy)/scale, z/height)
        indices = [j for j, p in enumerate(expected) if math.dist(p, point) < 1e-5]
        if len(indices) != 1:
            raise ValueError("不是标准基础形体")
        mapping.append(indices[0])
    edges = {frozenset((v, face[i-1])) for face in faces for i,v in enumerate(face)}
    if (len(set(mapping)) != n or len(mesh.edges) != len(edges)
            or {frozenset(mapping[i] for i in p.vertices) for p in mesh.polygons} != set(map(frozenset, faces))
            or {frozenset(mapping[i] for i in e.vertices) for e in mesh.edges} != edges):
        raise ValueError("拓扑与标准形体不符")
    return spec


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


def validate_transform(change):
    """插件与客户端分别检查封闭字段，角度使用度，平移使用场景内部单位。"""
    if (not isinstance(change, dict) or set(change) != {"kind", "axis", "value", "cube"}
            or type(change["cube"]) is not bool or type(change["value"]) not in (int, float)):
        raise ValueError("变换参数无效")
    kind, axis, value = change["kind"], change["axis"], change["value"]
    if kind == "scale":
        if axis != "XYZ" or not 0.001 <= value <= 1000 or value == 1:
            raise ValueError("请指定 0.001 至 1000 之间且不为 1 的等比倍数。")
    elif kind in ("rotate", "translate") and axis in ("X", "Y", "Z"):
        if kind == "rotate" and not 0.001 <= abs(value) < 360:
            raise ValueError("请指定至少 0.001 度且小于一周的旋转角度。")
        if kind == "translate" and not 0.000001 <= abs(value) <= 100000:
            raise ValueError("平移距离超出范围。")
    else:
        raise ValueError("不支持此变换。")


def _cube(obj):
    """不用物体名称猜测形状。仅识别局部轴对齐、六面闭合且缩放后边长一致的网格。"""
    mesh = obj.data
    if (len(mesh.vertices) != 8 or len(mesh.polygons) != 6 or len(mesh.edges) != 12
            or obj.modifiers or mesh.shape_keys):
        return False
    corners = [tuple(v.co) for v in mesh.vertices]
    bounds = [sorted(set(values)) for values in zip(*corners)]
    if len(set(corners)) != 8 or any(len(pair) != 2 for pair in bounds):
        return False
    lengths = [(hi - lo) * abs(k) for (lo, hi), k in zip(bounds, obj.scale)]
    planes = {frozenset(i for i, p in enumerate(corners) if p[j] == edge)
              for j, pair in enumerate(bounds) for edge in pair}
    return (math.isclose(min(lengths), max(lengths), rel_tol=1e-5)
            and {frozenset(face.vertices) for face in mesh.polygons} == planes)


def selected_mesh(window, area):
    """仅捕获当前视图层唯一选中的活动网格。未授予该模式时不枚举选区。"""
    layer = window.view_layer
    obj = layer.objects.active
    if (not obj or obj.type != "MESH" or obj.mode != "OBJECT" or area.spaces.active.local_view
            or not obj.visible_get(view_layer=layer, viewport=area.spaces.active)
            or not obj.select_get(view_layer=layer) or len(layer.objects) > 4096
            or any(other != obj and other.select_get(view_layer=layer) for other in layer.objects)):
        return None
    return obj


def relationships(scene, obj):
    """只读当前场景对该网格的直接引用和源物体上的阵列，不求值工程或执行脚本。"""
    if not obj or obj.type != "MESH" or obj.mode != "OBJECT" or len(obj.modifiers) > 128:
        raise ValueError("需要选中单个网格")
    # 计数包括当前场景中未显示的物体。不穷举其它场景或修改器依赖图。
    linked = (sum(1 for item in scene.objects if item.type == "MESH" and item.data == obj.data)
              if len(scene.objects) <= 4096 else None)
    arrays = [mod for mod in obj.modifiers if mod.type == "ARRAY"]
    single = arrays[0] if len(arrays) == 1 else None
    fixed = single.count if single and single.show_viewport and single.fit_type == "FIXED_COUNT" else None
    return dict(users=obj.data.users, linked=linked, modifiers=len(obj.modifiers), arrays=len(arrays), fixed=fixed)


def _can_transform(obj, window):
    """只修改本地独立、无驱动和无锁定的基础变换，避免影响子级或覆盖动画。"""
    return not (window.modal_operators or window.scene.library or obj.library or obj.override_library
                or obj.parent or obj.children or obj.constraints or obj.animation_data
                or obj.users_scene != (window.scene,) or obj.hide_select or obj.rotation_mode != "XYZ"
                or any(obj.lock_location) or any(obj.lock_rotation) or any(obj.lock_scale)
                or any(obj.delta_location) or any(obj.delta_rotation_euler) or tuple(obj.delta_scale) != (1, 1, 1)
                or any(not 1e-6 <= k <= 1e6 for k in obj.scale))


def _pose(obj):
    """将位置、XYZ 欧拉角及比例一起存入修订，禁止把原名、路径或指令从工程导出。"""
    return dict(uid=obj.session_uid, location=list(obj.location), angles=list(obj.rotation_euler),
                scale=list(obj.scale), cube=_cube(obj))


def validate_pose(pose):
    """校验共享区数值和长度，拒绝扩展字段、非数和无限值。"""
    if (not isinstance(pose, dict) or set(pose) != {"uid", "location", "angles", "scale", "cube"}
            or type(pose["uid"]) is not int or pose["uid"] <= 0 or type(pose["cube"]) is not bool):
        raise ValueError("物体状态不可用")
    for name in ("location", "angles", "scale"):
        v = pose[name]
        if (not isinstance(v, list) or len(v) != 3
                or any(type(k) not in (float, int) or not -1e6 <= k <= 1e6 for k in v)):
            raise ValueError("物体变换超出范围")


def _basis(angles):
    """按 Blender 的 XYZ 顺序计算旋转矩阵，不直接比较可能有多个表示的欧拉角。"""
    cx, cy, cz = map(math.cos, angles)
    sx, sy, sz = map(math.sin, angles)
    return [[cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
            [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
            [-sy, cy * sx, cy * cx]]


def _vectors(pose):
    """以场景坐标、比例和基矩阵的各行统一表达实际状态。"""
    return [pose["location"].copy(), pose["scale"].copy(), *_basis(pose["angles"])]


def _equivalent(left, right):
    """允许 Blender 单精度数据存储误差。"""
    return all(math.isclose(a, b, rel_tol=1e-6, abs_tol=8e-7) for u, v in zip(left, right, strict=True)
               for a, b in zip(u, v, strict=True))


def transform_target(before, change):
    """计算完整预期变换。世界轴旋转在原点固定的前提下左乘物体朝向。"""
    validate_pose(before)
    validate_transform(change)
    if change["cube"] and not before["cube"]:
        raise ValueError("无法核实选中的物体为立方体。请核对选区，或明确指定“选中物体”。")
    target = _vectors(before)
    value = change["value"]
    if change["kind"] == "scale":
        target[1] = [v * value for v in target[1]]
    elif change["kind"] == "translate":
        target[0]["XYZ".index(change["axis"])] += value
    else:
        axis = "XYZ".index(change["axis"])
        a, b = (axis + 1) % 3 + 2, (axis + 2) % 3 + 2
        angle = math.radians(value)
        c1, s1 = math.cos(angle), math.sin(angle)
        rows = list(zip(target[a], target[b]))
        target[a] = [c1 * x - s1 * y for x, y in rows]
        target[b] = [s1 * x + c1 * y for x, y in rows]
    if (any(abs(k) > 1e6 for k in target[0]) or any(not 1e-6 <= k <= 1e6 for k in target[1])
            or _equivalent(target, _vectors(before))):
        raise ValueError("变换超出范围或不足以可靠核实。")
    return target


def transformed(before, after, change):
    """同一物体的所有变换分量必须吻合，包括本次不应改变的轴。"""
    validate_pose(after)
    return (before["uid"] == after["uid"] and (not change["cube"] or after["cube"])
            and _equivalent(transform_target(before, change), _vectors(after)))


def _length(value, low, high):
    """所有长度以场景内部单位表示，布尔、非有限值及极端细分均不可用。"""
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"特征尺寸需在 {low:.6g} 到 {high:.6g} 之间")
    return value


def _section(profile, z):
    """沿已核对的外截面求给定高度的半径，禁止在截面外推算。"""
    for (a, x), (b, y) in zip(profile, profile[1:]):
        if a <= z <= b:
            return x + (y - x) * ((z - a) / (b - a))
    raise ValueError("接点超出轮廓")


def _profile(spec):
    """检查正向截面，底厚与径向壁厚分别限制，允许收颈和变径。"""
    profile = spec["profile"]
    if (not isinstance(profile, list) or not 2 <= len(profile) <= 16
            or any(not isinstance(p, list) or len(p) != 2 for p in profile)):
        raise ValueError("截面需要二至十六个高度、半径对")
    height = _length(profile[-1][0], 0.001, 1000)
    wall = _length(spec["wall"], height * .002, height * .25)
    base = _length(spec["base"], height * .002, height * .4)
    for i, (z, radius) in enumerate(profile):
        _length(z, profile[i - 1][0] + height * .0001 if i else 0, height if i else 0)
        _length(radius, wall * 1.3, height * 4)
    return [*profile, *[[z, r-wall] for z, r in reversed(profile) if z > base],
            [base, _section(profile, base)-wall]]


def _rings(rows, sides, *, capped=True):
    """连接有序截面，保留内外表面的方向，端面不使用重复中心点。"""
    vertices = [p for ring in rows for p in ring]
    faces = []
    if capped:
        faces.append(tuple(reversed(range(sides))))
    for i in range(len(rows)-1 if capped else len(rows)):
        a, b = i*sides, ((i+1) % len(rows))*sides
        for j in range(sides):
            k = (j+1) % sides
            faces.append((a+j, a+k, b+k, b+j))
    if capped:
        faces.append(tuple(range(len(vertices)-sides, len(vertices))))
    return vertices, faces


def _circle(count):
    """共用相同的环起点与绕向，便于按序回读。"""
    return [(math.cos(math.tau*i/count), math.sin(math.tau*i/count)) for i in range(count)]


def _path(spec, body):
    """在原参考件的径向平面上计算双端弧线或单端变径曲线。"""
    profile = body["profile"]
    height = profile[-1][0]
    r = _length(spec["radius"], height*.005, height*.2)
    reach = _length(spec["reach"], r*2.2, height*2)
    z0 = _length(spec["lo"], .01, .99)*height
    z1 = _length(spec["hi"], .01, 2)*height
    arc = spec["kind"] == "arc"
    if z0 <= r or z0+r >= height or z1 <= z0 or arc and (z1+r >= height or z1-z0 <= r*2.5):
        raise ValueError("接点、弧线间隙或末端高度无效")
    x0 = _section(profile, z0) - body["wall"]*.45
    if arc:
        x1 = _section(profile, z1) - body["wall"]*.45
        outside = (x0+x1)*.5 + reach
        bend = min((z1-z0)*.47, (outside-max(x0, x1))*.93)
        if bend <= r*1.1:
            raise ValueError("曲率不足以容纳截面")
    else:
        # 两端采用相同的长度精度限制。变径比例可以更大，沿途截面仍须为正且避开内壁。
        tip = _length(spec["tip"], height*.005, height*.2)
        if 2*(z1-z0)*max(r, tip) >= reach**2:
            raise ValueError("曲线过陡")
    for i in range(33):
        t = i/32
        if arc:
            # 用两段圆弧和相切直线分配行程，外伸加长时不压扁弯曲半径。
            end = i > 16
            j = 32-i if end else i
            ref, level, sign = (x1, z1, -1) if end else (x0, z0, 1)
            if j < 4:
                yield ref+(outside-bend-ref)*j/4, level, sign, 0, r
            elif j < 16:
                a = (j-4)*math.pi/22
                yield (outside-bend+bend*math.sin(a), level+sign*bend*(1-math.cos(a)),
                       sign*math.cos(a), math.sin(a), r)
            else:
                yield outside, (z0+z1)/2, 0, 1, r
        else:
            yield x0+reach*t, z0+(z1-z0)*t*t, reach, 2*(z1-z0)*t, r+(tip-r)*t


def feature_geometry(spec, body=None):
    """输出有限的旋转和扫掠几何。模型不能传入顶点、路径名或可执行表达式。"""
    if spec["kind"] == "revolve":
        circle = _circle(64)
        return _rings([[(r*x, r*y, z) for x, y in circle] for z, r in _profile(spec)], 64)
    angle = math.radians(_length(spec["angle"], -360, 360))
    ca, sa = math.cos(angle), math.sin(angle)
    circle = _circle(24)
    rows, inner = [], []
    profile = body["profile"]
    wall = body["wall"]
    arc = spec["kind"] == "arc"
    for i, (x, z, dx, dz, radius) in enumerate(_path(spec, body)):
        length = math.hypot(dx, dz)
        for factor, rings in ((1, rows),) if arc else ((1, rows), (.72, inner)):
            ring = []
            for c0, s in circle:
                # 横向基向量与法向量的叉积沿曲线方向。
                u, v = x - dz/length*s*radius*factor, c0*radius*factor
                h = z + dx/length*s*radius*factor
                if 0 <= h <= profile[-1][0]:
                    surface = _section(profile, h)
                    # 端面随参考件截面贴合。接点附近平滑消除偏移，远离接点仍按原路径扫掠。
                    distance = min(i, 32-i) if arc else i
                    if distance < 8:
                        contact = surface - wall*.45
                        if contact <= abs(v):
                            raise ValueError("局部截面不足以容纳接点")
                        t = distance/8
                        u += (math.sqrt(contact*contact-v*v) - (_section(profile, min(z, profile[-1][0]))-wall*.45)) * (
                            1 - t*t*(3-2*t))
                    offset = math.hypot(u, v) - surface
                    if offset < -.95*wall or (i == 0 or arc and i == 32) and offset > -.02*wall:
                        raise ValueError("截面穿入内腔或接点未贴合外壁")
                    if 12 <= i <= 20 and arc and offset < .35*radius:
                        raise ValueError("中段与外壁没有足够间隙")
                ring.append((u*ca-v*sa, u*sa+v*ca, h))
            rings.append(ring)
    return _rings(rows + inner[::-1], 24, capped=arc)


_FIELDS = {"revolve": {"profile", "wall", "base"},
           "arc": {"anchor", "angle", "lo", "hi", "reach", "radius"},
           "branch": {"anchor", "angle", "lo", "hi", "reach", "radius", "tip"}}


def check_feature(spec):
    """只允许封闭字段集和短引用标识。修改只给出要变化的数值。"""
    if not isinstance(spec, dict) or not isinstance(spec.get("kind"), str):
        raise ValueError("特征类型无效")
    name, kind = spec.get("id"), spec["kind"]
    if (not isinstance(name, str) or not 1 <= len(name) <= 12
            or not all(c.isalnum() or c in "_-" for c in name)):
        raise ValueError("部件标识无效")
    if kind == "adjust":
        fields = spec.get("fields")
        if (set(spec) != {"id", "kind", "fields"} or not isinstance(fields, dict) or not fields
                or not set(fields) <= _FIELDS["branch"]-{"anchor"}):
            raise ValueError("局部修改字段无效")
        for value in fields.values():
            _length(value, -2000, 2000)
    elif kind not in _FIELDS or set(spec) != _FIELDS[kind] | {"id", "kind"}:
        raise ValueError("未知特征或附加参数")
    elif kind == "revolve":
        _profile(spec)
    else:
        if not isinstance(spec["anchor"], str):
            raise ValueError("缺少参考部件")
        for key in _FIELDS[kind]-{"anchor"}:
            _length(spec[key], -2000, 2000)


def next_features(before, spec):
    """先验证完整方案。只允许引用已建的主体，已存在部件不能覆盖或改绑。"""
    check_feature(spec)
    after = dict(before)
    name = spec["id"]
    if spec["kind"] == "adjust":
        old = before.get(name)
        if not old or old["kind"] == "revolve" or not set(spec["fields"]) <= set(old):
            raise ValueError("当前只可修改已有扫掠件")
        spec = {**old, **spec["fields"]}
        if old == spec:
            raise ValueError("参数没有改变")
    elif (name in before or len(before) >= 4
          or (spec["kind"] == "revolve" and before) or (spec["kind"] != "revolve" and not before)):
        raise ValueError("每次共享可设计一个旋转主体和最多三个不同的扫掠件")
    if spec["kind"] != "revolve":
        ref = before.get(spec["anchor"])
        if not ref or ref["kind"] != "revolve":
            raise ValueError("缺少已核对的主体")
        for key, other in before.items():
            if key != name and other["kind"] != "revolve" and abs(
                    (other["angle"]-spec["angle"]+180) % 360-180) < 45:
                raise ValueError("相邻扫掠件角度过近")
        feature_geometry(spec, ref)
    after[name] = spec
    return after


def _buffers(points, faces):
    """保留 Blender 的单精度坐标、面顺序和环绕方向，避免只核对数量。"""
    return (array("f", (v for point in points for v in point)),
            array("i", (v for face in faces for v in face)), array("i", map(len, faces)))


def _same_buffer(items, key, expected):
    """批量读取实际网格，外部调整了一个顶点也会使原方案失效。"""
    actual = array(expected.typecode, [0])*len(expected)
    items.foreach_get(key, actual)
    return actual == expected


def _mesh_ok(mesh, buffers):
    """三维坐标、拓扑与绕向必须同时匹配闭合的设计网格。"""
    points, loops, sizes = buffers
    return (len(mesh.vertices)*3 == len(points) and len(mesh.loops) == len(loops)
            and len(mesh.polygons) == len(sizes) and len(mesh.edges)*2 == len(loops)
            and _same_buffer(mesh.vertices, "co", points)
            and _same_buffer(mesh.loops, "vertex_index", loops)
            and _same_buffer(mesh.polygons, "loop_total", sizes))


class Parts:
    """只持有一次授权生成的对象。撤销、改网格、换场景或改绑引用后停写。"""

    def __init__(self, scene):
        """固定根集合、游标和长度单位。原有工程物体从来不按名字查找。"""
        self.root = scene.collection
        self.point = tuple(scene.cursor.location)
        self.units = (scene.unit_settings.system, scene.unit_settings.scale_length)
        self.records = {}

    def inventory(self):
        """传回已验证的构造数据及本机身份，不暴露场景名称、路径或用户物体。"""
        return [[uid, spec] for obj, mesh, uid, spec, buffers in self.records.values()]

    def verify(self, scene, layer):
        """从视图层回读原件和求值结果。任何一项不符都不能继续提交。"""
        try:
            if (scene.collection != self.root or tuple(scene.cursor.location) != self.point
                    or self.units != (scene.unit_settings.system, scene.unit_settings.scale_length)):
                return False
            for obj, mesh, uid, spec, buffers in self.records.values():
                if (obj.session_uid != uid or obj.data != mesh or mesh.users != 1 or obj.mode != "OBJECT"
                        or obj.parent or obj.modifiers or obj.constraints or mesh.shape_keys or obj.children
                        or obj.animation_data or mesh.animation_data or obj.users_collection != (self.root,)
                        or obj.users_scene != (scene,) or not obj.visible_get(view_layer=layer)
                        or not _mesh_ok(mesh, buffers)):
                    return False
                evaluated = obj.evaluated_get(layer.depsgraph)
                if (not _mesh_ok(evaluated.data, buffers) or any(
                        evaluated.matrix_world[i][j] != (self.point[i] if j == 3 else int(i == j))
                        for i in range(3) for j in range(4))):
                    return False
            return True
        except (ReferenceError, RuntimeError, AttributeError, ValueError, TypeError):
            return False

    def write(self, data, scene, layer, spec):
        """一个命令只改变一件。修改保留对象和网格身份，其它对象、选区和相机不参与写入。"""
        active = layer.objects.active
        if active and active.mode != "OBJECT" or scene.library or not self.verify(scene, layer):
            raise ValueError("当前作品或原场景已改变")
        before = {part["id"]: part for uid, part in self.inventory()}
        after = next_features(before, spec)
        name = spec["id"]
        feature = after[name]
        points, faces = feature_geometry(feature, before.get(feature.get("anchor")))
        buffers = _buffers(points, faces)
        old = self.records.get(name)
        if old:
            obj, mesh, uid, _, previous = old
            if buffers[1:] != previous[1:] or len(buffers[0]) != len(previous[0]):
                raise ValueError("局部修改不能更换拓扑")
            mesh.vertices.foreach_set("co", buffers[0])
            mesh.update()
        else:
            mesh = data.meshes.new("NowTime " + name)
            obj = None
            try:
                mesh.from_pydata(points, [], faces)
                if mesh.validate():
                    raise ValueError("网格无效")
                mesh.update()
                for poly in mesh.polygons:
                    poly.use_smooth = len(poly.vertices) == 4
                obj = data.objects.new(mesh.name, mesh)
                obj.location = self.point
                self.root.objects.link(obj)
                uid = obj.session_uid
            except Exception:
                if obj is not None:
                    data.objects.remove(obj, do_unlink=True)
                if mesh.users == 0:
                    data.meshes.remove(mesh)
                raise
        self.records[name] = obj, mesh, uid, feature, buffers
        layer.update()
        if layer.objects.active != active or not self.verify(scene, layer):
            raise ValueError("操作已提交，未能核对网格和场景，请检查或撤销")


class Viewport:
    """在 Blender 主线程内保存场景、区域和用户授予的能力。"""

    def __init__(self, window, area, hwnd, writable, *, render_check=False, modeling=False,
                 selection=False, transform=False, parts=False):
        """只授权这一个区域，切换工程或工作区后失效。"""
        self.window, self.area, self.hwnd = window, area, hwnd
        import bpy
        self.version = list(bpy.app.version[:2])
        self.parts = Parts(window.scene) if parts and self.version[0] == 5 else None
        if sum((writable, render_check, modeling, selection, transform, parts)) > 1:
            raise ValueError("每次只允许一种共享范围")
        self.selected = self.pose = None
        self.transform = transform
        if selection or transform:
            obj = selected_mesh(window, area)
            if not obj or self.version[0] != 5 or obj.rotation_mode != "XYZ":
                raise ValueError("请选择单个 XYZ 欧拉旋转的网格物体")
            self.selected = (obj.session_uid, obj.data.session_uid)
        self.writable = writable
        self.render_check = render_check and not writable and not modeling
        self.modeling = modeling and not writable and self.version[0] == 5
        self.created = None
        self.pending = None
        self.result = None
        self.last_mesh = None
        self.example = None
        self.example_at = 0.
        self.study = None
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
        """仅在选中物体授权下提供数值变换，切换选区不能取得新物体的读写权限。"""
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
        if self.modeling or self.selected or self.parts:
            layer = w.view_layer
            if layer.as_pointer() != self.view_layer:
                raise ValueError("视图层已改变")
            units = w.scene.unit_settings
            scale = units.scale_length if units.system == "METRIC" else None
        if self.selected:
            obj = selected_mesh(w, a)
            same = (obj is not None and obj.rotation_mode == "XYZ"
                    and self.selected == (obj.session_uid, obj.data.session_uid))
            self.pose = _pose(obj) if same else None
            model = (bool(same and self.transform and _can_transform(obj, w)), scale, self.pose)
        if self.modeling or self.parts:
            position = tuple(w.scene.cursor.location)
            idle = (not w.modal_operators and not a.spaces.active.local_view and
                    (not active or active.mode == "OBJECT") and not w.scene.library)
            if self.parts:
                idle = idle and self.parts.verify(w.scene, layer)
            if self.result:
                self.result["current"] = bool(idle and self.verify_mesh())
            model = (idle, scale, position, w.scene.collection.session_uid,
                     self.result["current"] if self.result else None,
                     self.parts.inventory() if self.parts else None)
        state = (active.session_uid if active else 0, active.mode if active else "NONE",
                 len(w.scene.objects), bool(overlay.show_stats), bool(overlay.show_overlays), render, model)
        if state != self.last:
            self.last = state
            self.revision += 1
        return overlay

    def study_selected(self):
        """用户单独点选后短时共享关联计数，不改变原来的写入权限。"""
        self.study = None
        self.sample()
        obj = selected_mesh(self.window, self.area)
        if (not obj or self.version[0] != 5 or self.window.view_layer.as_pointer() != self.view_layer
                or self.selected and self.selected != (obj.session_uid, obj.data.session_uid)):
            raise ValueError("选区不符")
        relationships(self.window.scene, obj)
        self.study = obj.session_uid, obj.data.session_uid, perf_counter() + 90

    def project(self):
        """选区、数据或范围变化立即撤销。原授权即使仍有效也不能跟随新对象。"""
        if self.study:
            uid, mesh, deadline = self.study
            try:
                if perf_counter() < deadline and self.window.view_layer.as_pointer() == self.view_layer:
                    obj = selected_mesh(self.window, self.area)
                    if obj and (obj.session_uid, obj.data.session_uid) == (uid, mesh):
                        return relationships(self.window.scene, obj)
            except (ValueError, ReferenceError, RuntimeError, AttributeError):
                pass
            self.study = None
        return None

    def tick(self):
        """采样与写入在宿主主线程串行完成。回执必须包含写入后的实际观察。"""
        with self.channel.locked() as channel:
            request = channel.read().get("request")
            overlay = self.sample()
            if isinstance(request, dict) and request.get("id") != self.previous:
                self.apply(request, overlay)
                self.sample()
            _, mode, count, stats, overlays, render, model = self.last
            # 数值只短暂存在于当前共享。保留序号可识别漏掉的示范，不能借旧样例开始下一轮。
            if self.example and perf_counter() - self.example_at > 2:
                self.example[1] = None
            channel.write(dict(identity=self.identity, revision=self.revision, at=perf_counter(), mode=mode,
                               count=count, stats=stats, overlays=overlays, writable=self.writable,
                               render=render, ack=self.ack, version=self.version, modeling=self.modeling,
                               ready=bool(model and model[0]), scale=model[1] if model else None,
                               selection=bool(self.selected), transform=self.transform, pose=self.pose,
                               result=self.result, example=self.example, example_at=self.example_at,
                               project=self.project(), parts=self.parts.inventory() if self.parts else None))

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
        if self.parts:
            if set(request) != {"id", "identity", "revision", "until", "part"} or not self.last[-1][0]:
                return
            import bpy
            try:
                check_feature(request["part"])
                self.pending = (request["part"], deadline)
                with bpy.context.temp_override(window=self.window, area=self.area):
                    status = bpy.ops.nowtime.edit_part("EXEC_DEFAULT", True)
                if "FINISHED" in status:
                    self.sample()
                    self.ack = [key, True] if self.last[-1][0] else None
                    self.area.tag_redraw()
            except (ValueError, RuntimeError, TypeError, ReferenceError):
                self.ack = None
            finally:
                self.pending = None
            return
        if self.transform:
            if set(request) != {"id", "identity", "revision", "until", "change"} or not self.last[-1][0]:
                return
            import bpy
            change, before = request["change"], self.pose
            try:
                transform_target(before, change)
                self.pending = (change, before, deadline)
                with bpy.context.temp_override(window=self.window, area=self.area):
                    status = bpy.ops.nowtime.transform_selection("EXEC_DEFAULT", True)
                if "FINISHED" in status:
                    self.sample()
                    if self.last[-1][0] and transformed(before, self.pose, change):
                        self.ack = [key, True]
                    else:
                        self.ack = None  # 已进入写入，效果不明，绝不能当作未执行重试。
                    self.area.tag_redraw()
            except (ValueError, RuntimeError, TypeError, ReferenceError):
                self.ack = None
            finally:
                self.pending = None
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
        if not _background(self.hwnd) or perf_counter() >= deadline:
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
            if (host.revision != revision or not host.last[-1][0] or len(context.window_manager.windows) != 1
                    or not _background(host.hwnd) or perf_counter() >= deadline):
                return {"CANCELLED"}
            host.created = add_mesh(bpy.data, host.window, spec, position)
            return {"FINISHED"}

    class NOWTIME_OT_edit_part(bpy.types.Operator):
        bl_idname = "nowtime.edit_part"
        bl_label = "乌娜构造或修改单个部件"
        bl_options = {"UNDO", "INTERNAL"}

        def execute(self, context):
            """进入 Blender 的撤销栈前再次核实权限、路由与现场。"""
            host = _host
            if not host or not host.parts or not host.pending or host.window != context.window:
                return {"CANCELLED"}
            spec, deadline = host.pending
            host.pending = None
            revision = host.revision
            host.sample()
            if (host.revision != revision or not host.last[-1][0] or len(context.window_manager.windows) != 1
                    or not _background(host.hwnd) or perf_counter() >= deadline):
                return {"CANCELLED"}
            host.parts.write(bpy.data, host.window.scene, host.window.view_layer, spec)
            return {"FINISHED"}

    class NOWTIME_OT_transform_selection(bpy.types.Operator):
        bl_idname = "nowtime.transform_selection"
        bl_label = "乌娜变换选中物体"
        bl_options = {"UNDO", "INTERNAL"}

        def execute(self, context):
            """最后一次核对目标，单项写入纳入宿主撤销栈。"""
            host = _host
            if not host or not host.transform or not host.pending or host.window != context.window:
                return {"CANCELLED"}
            change, before, deadline = host.pending
            host.pending = None
            target = transform_target(before, change)
            obj = host.window.view_layer.objects.active
            if change["kind"] == "rotate":
                from mathutils import Matrix
                angles = Matrix(target[2:]).to_euler("XYZ", obj.rotation_euler)
            revision = host.revision
            host.sample()
            if (host.revision != revision or not host.last[-1][0] or host.pose != before
                    or len(context.window_manager.windows) != 1 or obj != host.window.view_layer.objects.active
                    or not _background(host.hwnd) or perf_counter() >= deadline):
                return {"CANCELLED"}
            if change["kind"] == "rotate":
                obj.rotation_euler = angles
            elif change["kind"] == "translate":
                obj.location = target[0]
            else:
                obj.scale = target[1]
            host.window.view_layer.update()
            return {"FINISHED"}

    class NOWTIME_OT_view(bpy.types.Operator):
        bl_idname = "nowtime.viewport"
        bl_label = "视口协作"
        mode: bpy.props.EnumProperty(items=[("READ", "只读", ""), ("CHECK", "只读检查渲染设置", ""),
                                           ("STATS", "视口统计", ""), ("MESH", "新增基础物体", ""),
                                           ("PARTS", "设计本次新增部件", ""),
                                           ("SELECTION", "只读选中物体的变换", ""),
                                           ("TRANSFORM", "允许变换选中物体", ""),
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
                                 render_check=self.mode == "CHECK", modeling=self.mode == "MESH",
                                 selection=self.mode == "SELECTION", transform=self.mode == "TRANSFORM",
                                 parts=self.mode == "PARTS")
                _host.tick()
                if not bpy.app.timers.is_registered(_refresh):
                    bpy.app.timers.register(_refresh)
            except (OSError, ValueError, ReferenceError, RuntimeError):
                _stop()
                self.report({"ERROR"}, "请只选中一个 XYZ 欧拉旋转的网格物体并退出局部视图"
                            if self.mode in ("SELECTION", "TRANSFORM") else "无法建立本机视口协作")
                return {"CANCELLED"}
            return {"FINISHED"}

    class NOWTIME_OT_example(bpy.types.Operator):
        bl_idname = "nowtime.share_example"
        bl_label = "向乌娜示范选中形体的参数"
        bl_description = "仅共享形体、局部尺寸及边数。新建时使用当时的 3D 游标位置"

        def execute(self, context):
            """没有主动点选就不读取网格，示范本身不修改任何场景对象。"""
            host = _host
            if (not host or not host.modeling or context.area != host.area or context.window != host.window
                    or not _belongs(host.hwnd)):
                return {"CANCELLED"}
            try:
                host.sample()
                if not host.last[-1][0]:
                    raise ValueError("场景未就绪")
                spec = example_geometry(selected_mesh(host.window, host.area))
                host.example_at = perf_counter()
                host.example = [(host.example[0] if host.example else 0) + 1, spec]
            except (ValueError, ReferenceError, AttributeError, RuntimeError):
                self.report({"ERROR"}, "请选择单个标准立方体、圆柱或默认 UV 球，保持原始旋转和比例")
                return {"CANCELLED"}
            self.report({"INFO"}, "已提供基础形体参数，请在乌娜中核对示范")
            return {"FINISHED"}

    class NOWTIME_OT_study(bpy.types.Operator):
        bl_idname = "nowtime.study_mesh"
        bl_label = "分享选中网格的关联计数"
        bl_description = "仅在 90 秒内共享引用数、修改器与阵列计数。换选区或结束共享即停止"

        def execute(self, context):
            """不会上传对象名、项目路径、脚本或顶点数据。"""
            host = _host
            if (not host or context.area != host.area or context.window != host.window
                    or not _belongs(host.hwnd)):
                return {"CANCELLED"}
            try:
                host.study_selected()
            except (ValueError, ReferenceError, RuntimeError, AttributeError):
                self.report({"ERROR"}, "请在已共享视口的物体模式中只选一个可见网格")
                return {"CANCELLED"}
            self.report({"INFO"}, "请在乌娜的任务菜单中点「整理工程经验」")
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
                ui.operator("nowtime.study_mesh", text="分享选中网格的关联计数（90 秒）")
                if _host.render_check:
                    ui.label(text="含相机是否已指定、尺寸与帧范围")
                if _host.modeling:
                    ui.label(text="允许在 3D 游标处新增基础物体")
                    ui.operator("nowtime.share_example", text="向乌娜示范选中形体的参数")
                elif _host.parts:
                    ui.label(text="共享并允许设计本次新增部件")
                    ui.label(text="固定当前游标，移位或外部编辑后暂停")
                elif _host.selected:
                    ui.label(text="允许变换授权时的选中物体" if _host.transform else "只读授权物体的位置、角度与比例")
                    if not _host.pose:
                        ui.label(text="原物体未选中或处于编辑状态")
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
                ui.label(text="将共享本次部件参数并允许本机程序")
                ui.label(text="创建轮廓和修改本次新增的扫掠部件")
                ui.operator("nowtime.viewport", text="共享并允许设计本次新增部件").mode = "PARTS"
                ui.separator()
                ui.label(text="只选中一个网格，附加位置、角度与比例")
                ui.operator("nowtime.viewport", text="只读共享选中物体的变换").mode = "SELECTION"
                ui.label(text="授权变换会允许同一登录会话的本地程序")
                ui.label(text="请求平移、旋转和缩放该物体")
                ui.operator("nowtime.viewport", text="共享并允许变换选中物体").mode = "TRANSFORM"
                ui.separator()
                ui.label(text="附加相机是否已指定、尺寸与帧范围")
                ui.operator("nowtime.viewport", text="只读共享视口与渲染设置").mode = "CHECK"

    _classes = (NOWTIME_OT_create_mesh, NOWTIME_OT_edit_part, NOWTIME_OT_transform_selection,
                NOWTIME_OT_view, NOWTIME_OT_example,
                NOWTIME_OT_study, NOWTIME_PT_view)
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
