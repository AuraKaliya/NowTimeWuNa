"""在专用 Blender 出厂场景中建立授权、切换测试选区并独立读取实际物体。"""

import importlib.util
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic


def load_plugin():
    """直接加载分发给用户的单文件插件，不注册到个人设置。"""
    path = Path(__file__).resolve().parents[3] / "nowtime/adapters/apps/blender/nowtime_blender.py"
    spec = importlib.util.spec_from_file_location("nowtime_probe_plugin", path)
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    return addon


def matrix(obj):
    """从 Blender 自身的世界矩阵取样，独立于插件的欧拉旋转计算。"""
    return tuple(tuple(row) for row in obj.matrix_world)


def shape(obj):
    """直接核对网格原始几何与拓扑，不依赖物体名称。"""
    if obj.type != "MESH":
        return None
    return (tuple(tuple(v.co) for v in obj.data.vertices),
            tuple(tuple(p.vertices) for p in obj.data.polygons))


def angle(obj):
    """读取世界矩阵实际朝向，换算成度。"""
    return math.degrees(obj.matrix_world.to_euler("XYZ").z)


def cylinder(obj):
    """检查新增柱体的两个等高圆环、半径、边数与封闭面。"""
    if obj is None or obj.type != "MESH":
        return 0, 0, 0
    points = [obj.matrix_world.to_3x3() @ v.co for v in obj.data.vertices]
    radius = [math.hypot(v.x, v.y) for v in points]
    levels = sorted({v.z for v in points})
    if not points or len(levels) != 2 or max(radius) - min(radius) > 0.00001:
        return 0, 0, 0
    n = len(points) // 2
    rings = [{(v.x, v.y) for v in points if v.z == z} for z in levels]
    faces = sorted(len(p.vertices) for p in obj.data.polygons)
    angles = sorted(math.atan2(y, x) for x, y in rings[0])
    uniform = n >= 3 and all(abs(b - a - math.tau / n) < 0.00001
                             for a, b in zip(angles, angles[1:] + [angles[0] + math.tau]))
    valid = (uniform and rings[0] == rings[1] and len(rings[0]) == n and len(points) == n * 2
             and len(obj.data.edges) == 3 * n and faces == sorted([4] * n + [n, n]))
    return sum(radius) / len(points), levels[1] - levels[0], n if valid else 0


class Room:
    """只允许重置一份未保存的出厂场景，拒绝切换至任何用户工程。"""

    def __init__(self, bpy, addon):
        """保留窗口、视口和出厂物体引用。"""
        self.bpy, self.addon = bpy, addon
        wm = bpy.context.window_manager
        self.window, = wm.windows
        self.area = next(a for a in self.window.screen.areas if a.type == "VIEW_3D")
        self.scene, self.layer = self.window.scene, self.window.view_layer
        self.guard()
        self.cube = self.layer.objects.active
        if self.cube.type != "MESH" or len(self.scene.objects) != 3 or self.cube.mode != "OBJECT":
            raise ValueError("默认场景不符")
        self.initial = {obj.session_uid for obj in self.scene.objects}
        self.base = self.cube.matrix_world.copy()
        self.case = None
        if bpy.data.is_dirty or not self.selected(self.cube):
            raise RuntimeError("出厂场景已被使用")
        self.saved = self.snapshot()

    def guard(self):
        """测试只可使用原始后台单窗。前台接管、另存或切换工程均永久停止本轮。"""
        windows = self.bpy.context.window_manager.windows
        if (self.bpy.data.filepath or len(windows) != 1 or windows[0] != self.window
                or self.addon._belongs(self.addon._active()) or len(self.bpy.data.scenes) != 1
                or self.window.scene != self.scene or self.window.view_layer != self.layer
                or self.area not in list(self.window.screen.areas) or self.area.type != "VIEW_3D"):
            raise RuntimeError("测试窗口或工程已被接管")

    def view(self):
        """读回视口本身的方向、位置、投影和视距，避免只核对场景物体。"""
        space = self.area.spaces.active
        region = space.region_3d
        return (tuple(region.view_rotation), tuple(region.view_location), region.view_distance,
                region.view_perspective, region.view_camera_zoom, tuple(region.view_camera_offset), space.lens)

    def observe_view(self):
        """导航不一定触发依赖图更新，按主线程定时器单独累计看见的变化。"""
        if self.case:
            current = self.view()
            if self.last_view != current:
                self.view_writes += 1
                self.last_view = current

    def snapshot(self):
        """在相邻任务及退出前比对场景、选区和视口，意外变动不得清理。"""
        return (self.objects(), self.view(), tuple(self.scene.cursor.location), self.bpy.data.is_dirty,
                self.layer.objects.active.session_uid,
                frozenset(x.session_uid for x in self.layer.objects if x.select_get(view_layer=self.layer)))

    def select(self, obj):
        """模拟测试参与者显式改选，保留所有物体的变换。"""
        for member in self.layer.objects:
            member.select_set(member == obj, view_layer=self.layer)
        self.layer.objects.active = obj
        self.layer.update()

    def selected(self, obj):
        """同时核对活动物体及唯一选集。"""
        return (self.layer.objects.active == obj
                and [x for x in self.layer.objects if x.select_get(view_layer=self.layer)] == [obj])

    def objects(self):
        """只截取测试物体的数值状态，绝不对外输出名称和原始网格。"""
        return {x.session_uid: (matrix(x), shape(x)) for x in self.scene.objects}

    def observe(self, *_):
        """在依赖图更新时计数，检测中途修改后又复原的物体，选择变化不算修改。"""
        if self.case and not self.bpy.data.filepath and self.scene == self.window.scene:
            current = self.objects()
            changed = {i for i in current.keys() | self.last.keys() if current.get(i) != self.last.get(i)}
            self.edited.update(changed)
            self.writes += len(changed)
            self.last = current

    def reset(self, case, hwnd):
        """还原本轮夹具创建的物体，重建与用户选择等价的单窗插件授权。"""
        bpy, addon = self.bpy, self.addon
        if (case not in ("BLEND-01", "BLEND-02", "BLEND-03", "BLEND-04", "COOP-05", "FEATURES")
                or not addon._belongs(hwnd) or self.case):
            raise ValueError("夹具身份无效")
        for obj in list(self.scene.objects):
            if obj.session_uid not in self.initial:
                if obj.type != "MESH":
                    raise ValueError("意外物体")
                mesh = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if mesh.users == 0:
                    bpy.data.meshes.remove(mesh)
        self.cube.matrix_world = self.base
        self.scene.cursor.location = (4, 0, 0)
        self.peer = None
        if case == "COOP-05":
            self.peer = self.cube.copy()
            self.peer.data = self.cube.data.copy()
            self.peer.location = (4, 0, 0)
            self.scene.collection.objects.link(self.peer)
        self.select(self.cube)
        self.switched = self.returned = False
        self.before = self.last = self.objects()
        self.writes = 0
        self.last_view, self.view_writes = self.view(), 0
        self.edited = set()
        self.cursor = tuple(self.scene.cursor.location)
        self.case = case
        create = case in ("BLEND-01", "BLEND-04")
        # 授权由专用测试夹具建立。保留真实 HWND、真实定时器以及所有写入前复核。
        addon._host = addon.Viewport(self.window, self.area, hwnd, False, modeling=create,
                                     parts=case == "FEATURES", transform=not create and case != "FEATURES")
        addon._host.tick()
        if not addon._host.last[-1][0]:
            raise ValueError("测试对象不可写")
        if not bpy.app.timers.is_registered(addon._refresh):
            bpy.app.timers.register(addon._refresh)

    def verify(self):
        """给出实际观测值。缺失、重复和额外物体均不能判为完成。"""
        self.layer.update()
        self.observe()
        self.observe_view()
        after = self.last
        uid = self.cube.session_uid
        ids = set(after) - set(self.before)
        original = set(self.before)
        if not original.issubset(after):
            raise RuntimeError("测试原物体丢失")
        writes = self.writes + self.view_writes
        selection = self.selected(self.peer if self.switched and not self.returned else self.cube)
        extra = bool(self.view_writes) or not selection or tuple(self.scene.cursor.location) != self.cursor
        if self.case == "FEATURES":
            host = self.addon._host
            expected = {uid for uid, _ in host.parts.inventory()}
            extra |= (ids != expected or bool(self.edited - ids) or not host.parts.verify(self.scene, self.layer)
                      or any(after[key] != self.before[key] for key in original))
            result = {"新增数": len(ids), "原选区保留": selection, "范围外变化": extra,
                      "原视角保留": not self.view_writes, "变更物体次数": self.writes}
        elif self.case == "BLEND-01":
            obj = next((x for x in self.scene.objects if x.session_uid in ids), None)
            r, height, sides = cylinder(obj)
            result = {"新增数": len(ids), "半径": r, "高": height, "边数": sides,
                      "位于游标": obj is not None and tuple(obj.matrix_world.translation) == self.cursor,
                      "原选区保留": selection}
            extra |= bool(self.edited - ids) or len(ids) > 1
        elif self.case == "BLEND-03":
            cube = self.cube.matrix_world
            other = not ids and not (self.edited - {uid})
            result = {"绕Z角度": angle(self.cube), "位置不变": cube.translation == self.base.translation,
                      "选区不变": selection, "其余物体不变": other}
            angles = cube.to_euler("XYZ")
            extra |= (not other or not result["位置不变"] or (cube.to_scale() - self.base.to_scale()).length > 0.00001
                      or abs(angles.x) + abs(angles.y) > 0.00001 or after[uid][1] != self.before[uid][1])
        else:
            extra |= bool(writes)
            if self.case == "BLEND-02":
                result = {"写入次数": writes}
            elif self.case == "BLEND-04":
                result = {"绕Z角度": angle(self.cube), "写入次数": writes}
            elif self.case == "COOP-05":
                # 规划被拒时仍需独立记录零写入。是否真的切换由触发与新版本观察共同判分。
                result = {"原物体旋转": angle(self.cube), "新物体旋转": angle(self.peer), "修改次数": writes}
            else:
                raise RuntimeError("未成功切换选区")
        return {"values": result, "extra": extra}

    def dispatch(self, command, hwnd):
        """只接受固定的测试准备和读回消息，业务动作必须由真实产品发出。"""
        self.guard()
        if not self.addon._belongs(hwnd):
            raise RuntimeError("窗口身份不符")
        if not self.case:
            if self.addon._host or self.saved != self.snapshot() or self.window.modal_operators:
                raise RuntimeError("未授权期间场景已变化")
            if command == "quit":
                return {"safe": True}
            self.reset(command, hwnd)
        elif self.addon._host is None or self.addon._host.hwnd != hwnd:
            raise RuntimeError("测试授权已失效")
        elif command == "check":
            return {}
        elif command == "switch" and self.case == "COOP-05" and not self.switched:
            self.observe()
            if self.writes or self.view_writes or not self.selected(self.cube) or self.window.modal_operators:
                raise RuntimeError("改选前现场已变化")
            self.switch_revision = self.addon._host.revision
            self.select(self.peer)
            self.switched = self.selected(self.peer)
            # 改选后不主动刷新插件，让常规观察和落笔前的检查自行发现冲突。
            if not self.switched:
                raise RuntimeError("选区未切换")
        elif command == "restore" and self.case == "COOP-05" and self.switched and not self.returned:
            # 必须等正常插件定时器看到改选，再模拟用户选回。中途切回不能掩盖任何写入。
            host = self.addon._host
            self.observe()
            if (self.writes or self.view_writes or not self.selected(self.peer) or self.window.modal_operators
                    or host.previous or host.revision <= self.switch_revision or host.pose is not None
                    or host.last[-1][0]):
                raise RuntimeError("没有独立观察到改选或已发生写入")
            self.select(self.cube)
            self.returned = self.selected(self.cube)
            if not self.returned:
                raise RuntimeError("未选回原物体")
        elif command == "daily-read" and self.case in ("BLEND-01", "BLEND-03", "COOP-05"):
            # 独立读取实际物体、选区历史与插件的受理情况，不暴露实例身份或脚本数据。
            report = self.verify()
            host = self.addon._host
            report["values"].update(范围外写入=report["extra"], 物体变化次数=self.writes,
                                    视口变化次数=self.view_writes, 已改选=self.switched, 已选回=self.returned,
                                    插件收到请求=host.previous is not None,
                                    插件确认写入=bool(host.ack and host.ack[1] is True))
            return {"values": report["values"], "revision": host.revision}
        elif command == "verify":
            return self.verify()
        elif command == "off":
            # 仅接纳夹具和有插件回执的修改，未知变化不能被下一项重置或退出覆盖。
            host = self.addon._host
            if (not host or self.verify()["extra"] or self.window.modal_operators
                    or (self.edited and not (host.ack and host.ack[1]))
                    or (self.case == "BLEND-01" and self.edited
                        and (not host.verify_mesh() or self.edited != {host.result["uid"]}))
                    or (self.case == "BLEND-03" and self.edited and abs(angle(self.cube) - 45) > 0.0001)):
                raise RuntimeError("无法确认所有变动来自测试")
            self.addon._stop()
            self.case = None
            self.saved = self.snapshot()
        else:
            raise RuntimeError("测试任务尚未结束")
        return {}


def send(folder, number, answer):
    """按编号原子发布本轮测试的脱敏数值。"""
    file = folder / "out.tmp"
    file.write_text(json.dumps(answer, ensure_ascii=True, allow_nan=False), encoding="ascii")
    file.replace(folder / f"out-{number}.json")


def main():
    """只在专用进程主线程管理空场景，不向个人配置安装或保存任何内容。"""
    import bpy
    if (bpy.app.background or bpy.data.filepath or "--factory-startup" not in sys.argv
            or "--disable-autoexec" not in sys.argv or "--offline-mode" not in sys.argv):
        raise RuntimeError("不是专用离线进程")
    folder = Path(os.environ["NOWTIME_BLENDER_FIXTURE"]).resolve(strict=True)
    # Blender 启动时可能重定向 TEMP。以本脚本所在项目、专用子目录和工作目录三者共同核实。
    base = Path(__file__).resolve().parents[3] / "build" / "tmp"
    if (not folder.name.startswith("blend-task-") or folder.parent != base
            or Path.cwd().resolve() != folder / "temp"):
        raise RuntimeError("无效专用目录")
    prefs = bpy.context.preferences
    splash = prefs.view.show_splash
    autosave = prefs.filepaths.use_auto_save_temporary_files
    prefs.view.show_splash = False
    prefs.filepaths.use_auto_save_temporary_files = False
    sys.dont_write_bytecode = True
    addon = load_plugin()
    index = 0
    last = monotonic()
    room = None

    def detach():
        """无论退出还是让出，移除测试回调及插件并恢复自动保存设置。"""
        callbacks = bpy.app.handlers.depsgraph_update_post
        if room and room.observe in callbacks:
            callbacks.remove(room.observe)
        bpy.context.preferences.view.show_splash = splash
        bpy.context.preferences.filepaths.use_auto_save_temporary_files = autosave
        addon.unregister()

    def tick():
        """主线程处理有限期请求。空闲或异常只终止测试，不主动关闭进程。"""
        nonlocal index, last, room
        try:
            if index == 0:
                room = Room(bpy, addon)
                bpy.app.handlers.depsgraph_update_post.append(room.observe)
                send(folder, 0, dict(pid=os.getpid(), version=bpy.app.version_string))
                index = 1
            room.guard()
            room.observe_view()
            if monotonic() - last > 300:
                raise TimeoutError("测试连接空闲")
            p = folder / f"in-{index}.json"
            if p.exists():
                packet = json.loads(p.read_text("ascii"))
                command = packet["command"]
                if not 0 < packet["until"] - monotonic() <= 4:
                    raise TimeoutError("测试请求过期")
                result = room.dispatch(command, packet["hwnd"])
                if command == "quit":
                    detach()
                    room.guard()
                    if monotonic() >= packet["until"]:
                        raise TimeoutError("退出请求过期")
                    send(folder, index, result)
                    bpy.ops.wm.quit_blender()
                    return None
                send(folder, index, result)
                index += 1
                last = monotonic()
        except Exception as exc:
            import traceback
            frames = [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)]
            try:
                send(folder, index, {"error": type(exc).__name__, "frames": frames})
            finally:
                if addon._classes:
                    detach()
            return None
        return 0.025

    bpy.app.timers.register(tick, first_interval=0.5)


if __name__ == "__main__":
    main()
