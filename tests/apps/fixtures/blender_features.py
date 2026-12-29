"""仅在 Blender --background 的一次性出厂场景执行。只读测量与绘制使用实际求值物体。"""

import hashlib
import json
import math
import os
from pathlib import Path
import sys
from time import perf_counter

import bpy
import bmesh
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blender_tasks import load_plugin, matrix, shape


def fingerprint(obj):
    """用原始数据、拓扑、世界变换和选区检查原物体与未改部件。"""
    return hashlib.sha256(repr((obj.session_uid, obj.data.session_uid, matrix(obj), shape(obj),
                                obj.select_get(), obj.mode)).encode()).hexdigest()


def mesh_info(obj, layer):
    """独立加载求值网格，核对流形、方向、体积和实际尺寸。"""
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.evaluated_get(layer.depsgraph).data)
        info = dict(uid=obj.session_uid, mesh=obj.data.session_uid, digest=fingerprint(obj),
                    manifold=all(e.is_manifold and e.is_contiguous for e in bm.edges),
                    volume=bm.calc_volume(signed=True), size=list(obj.dimensions))
        return info, BVHTree.FromBMesh(bm), [v.co.copy() for v in bm.verts]
    finally:
        bm.free()


def end_ring(obj):
    """从实测的外端共面环识别孔径和外半径。遍历相同法向的面，不读取构造参数或固定环编号。"""
    planes = {}
    for face in obj.data.polygons:
        n = face.normal
        if n.z <= 0 or len(face.vertices) != 4:
            continue
        plane = (*[round(c, 3) for c in n], round(n.dot(face.center), 3))
        planes.setdefault(plane, set()).update(face.vertices)
    for indexes in sorted(planes.values(), key=len, reverse=True):
        if len(indexes) < 16:
            break
        points = [obj.data.vertices[i].co for i in indexes]
        center = sum(points, Vector())/len(points)
        radii = [(p-center).length for p in points]
        lo, hi = min(radii), max(radii)
        if 0 < lo < .95*hi and all(min(abs(v-lo), abs(v-hi)) < .001*hi for v in radii):
            return dict(outer=hi, inner=lo, height=center.z)
    return None


def measure(objects, layer):
    """双向射线量底厚，按实测高度查内外壁。检测真实接触、内腔穿入和空间间隙。"""
    if not objects:
        return []
    result, body, vertices = mesh_info(objects[0], layer)
    height = max(p.z for p in vertices)
    rim = max(p.xy.length for p in vertices if p.z == height)
    floor = body.ray_cast((0, 0, 2*height), (0, 0, -1))[0]
    bottom = body.ray_cast((0, 0, -height), (0, 0, 1))[0]
    limit = max(p.xy.length for p in vertices)*2
    result.update(height=height, rim=rim, depth=height-floor.z, base=floor.z-bottom.z, sections=[])
    for ratio in (.25, .5, .73, .90, .98):
        z = ratio*height
        outer = body.ray_cast((limit, 0, z), (-1, 0, 0))[0]
        inner = body.ray_cast((0, 0, z), (1, 0, 0))[0]
        result["sections"].append([ratio, outer.x, inner.x if inner else 0.])
    values = [result]
    for obj in objects[1:]:
        info, piece, points = mesh_info(obj, layer)
        contact = sorted({j for _, j in body.overlap(piece)})
        z_values = [obj.data.polygons[i].center.z for i in contact]
        clearance, cavity = [], []
        for p in points:
            if not floor.z < p.z < height:
                continue
            d = Vector((p.x, p.y, 0)).normalized()
            center = Vector((0, 0, p.z))
            inside = body.ray_cast(center, d)[0]
            outside = body.ray_cast(center+d*limit, -d)[0]
            if inside is None or outside is None:
                raise ValueError("内外壁缺失")
            cavity.append(p.xy.length-inside.xy.length)
            clearance.append(p.xy.length-outside.xy.length)
        mid = (min(z_values)+max(z_values))/2 if z_values else 0.
        info.update(extent=max(p.xy.length for p in points), outlet=end_ring(obj),
                    contact_faces=len(contact), low_contact=min(z_values, default=0),
                    high_contact=max(z_values, default=0), penetration_margin=min(cavity, default=-1),
                    outside=max(clearance, default=0))
        if z_values and max(z_values)-min(z_values) > height*.24:
            middle = [p for p in points if abs(p.z-mid) < .055*height]
            info["middle_gap"] = min((p.xy.length - body.ray_cast((limit, 0, p.z), (-1, 0, 0))[0].x
                                      for p in middle), default=-1)
        values.append(info)
    return values


def render(parts, folder, index, angle):
    """单独的摄影棚仅链接本轮生成物体的几何副本。原场景、活动相机与视角保持不变。"""
    studio = bpy.data.scenes.new("Inspection")
    studio.render.engine = "CYCLES"
    studio.cycles.device = "CPU"
    studio.cycles.samples = 6
    studio.cycles.use_denoising = True
    studio.render.resolution_x = 512
    studio.render.resolution_y = 448
    studio.render.resolution_percentage = 100
    studio.render.image_settings.file_format = "JPEG"
    studio.render.image_settings.quality = 94
    studio.world = bpy.data.worlds.new("Softbox")
    studio.world.color = (.48, .52, .61)
    studio.view_settings.view_transform = "AgX"
    studio.view_settings.look = "AgX - Medium High Contrast"

    def link(name, data, point):
        """所有临时对象只属于摄影棚。"""
        obj = bpy.data.objects.new(name, data)
        studio.collection.objects.link(obj)
        obj.location = point
        return obj

    material = bpy.data.materials.new("Glaze")
    material.diffuse_color = (.16, .52, .56, 1.)
    material.roughness = .31
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (.085, .39, .44, 1.)
    shader.inputs["Roughness"].default_value = .3
    pts = []
    for part in parts:
        mesh = part.data.copy()
        mesh.materials.append(material)
        link(part.name, mesh, (0, 0, 0))
        pts.extend(v.co.copy() for v in mesh.vertices)
    camera = link("Lens", bpy.data.cameras.new("Lens"), (0, 0, 0))
    camera.data.type = "ORTHO"
    studio.camera = camera
    for name, direction, power, size in (("Left", (-3, -4, 5), 420, 4),
                                         ("Edge", (2, 3, 4), 580, 3)):
        data = bpy.data.lights.new(name, "AREA")
        data.energy = power
        data.shape = "DISK"
        data.size = size
        obj = link(name, data, direction)
        obj.rotation_euler = (-obj.location).to_track_quat("-Z", "Y").to_euler()
    paths = []
    scale = max(p.z for p in pts)
    for obj in studio.objects:
        if obj.type == "LIGHT":
            obj.location *= scale
            obj.data.energy *= scale**2
            obj.data.size *= scale
    camera.data.clip_start = scale*.01
    camera.data.clip_end = scale*100
    for view, elevation, offset in (("side", .05, 0), ("above", 1.12, -.48)):
        a = math.radians(angle) + offset
        direction = Vector((math.sin(a), -math.cos(a), elevation)).normalized()
        rotation = (-direction).to_track_quat("-Z", "Y")
        projected = [rotation.inverted() @ p for p in pts]
        lower = Vector([min(p[i] for p in projected) for i in range(3)])
        upper = Vector([max(p[i] for p in projected) for i in range(3)])
        camera.rotation_euler = rotation.to_euler()
        camera.location = rotation @ ((lower+upper)/2) + direction*8*scale
        camera.data.ortho_scale = max(upper.x-lower.x, (upper.y-lower.y)*512/448)*1.23
        path = folder / f"{index}-{view}.jpg"
        studio.render.filepath = str(path)
        bpy.ops.render.render(scene=studio.name, write_still=True)
        paths.append(path.name)
    # 附件只含摄影棚和当轮几何的副本，未将夹具或原对象写入文件。
    studio.render.filepath = "//preview"
    bpy.data.libraries.write(str(folder / f"{index}-studio.blend"), {studio}, compress=True)
    bpy.data.scenes.remove(studio)
    return paths


def main():
    """使用独立进程的管道，模型和产品均不能选择测试路径或发出脚本。"""
    if not bpy.app.background or bpy.data.filepath or len(bpy.context.scene.objects) != 3:
        raise RuntimeError("只接受后台出厂场景")
    folder = Path(sys.argv[-1]).resolve()
    addon = load_plugin()
    scene, layer = bpy.context.scene, bpy.context.view_layer
    scene.cursor.location = (4, 0, 0)
    originals = {obj.session_uid: fingerprint(obj) for obj in scene.objects}
    active = layer.objects.active
    parts = addon.Parts(scene)
    revision = 1
    identity = os.urandom(12).hex()
    print("NT " + json.dumps({"version": bpy.app.version_string}), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req == "exit":
            break
        reply = {}
        if isinstance(req, dict) and set(req) == {"part"}:
            parts.write(bpy.data, scene, layer, req["part"])
            revision += 1
        elif req == "measure":
            by_id = {obj.session_uid: obj for obj in scene.objects}
            objects = [by_id[uid] for uid, _ in parts.inventory()]
            reply["geometry"] = measure(objects, layer)
            angles = [spec["angle"] for _, spec in parts.inventory() if spec["kind"] == "arc"]
            if objects:
                reply["images"] = render(objects, folder, revision, angles[0] if angles else 0)
        elif req == "tamper":
            mesh = list(parts.records.values())[0][1]
            mesh.vertices[0].co.x += .003
            mesh.update()
            layer.update()
        elif req != "observe":
            raise ValueError("未知请求")
        reply["originals"] = (originals == {o.session_uid: fingerprint(o) for o in scene.objects
                                             if o.session_uid in originals} and layer.objects.active == active
                              and len(scene.objects) == len(originals)+len(parts.records))
        reply["frame"] = dict(identity=identity, revision=revision, at=perf_counter(), count=len(scene.objects),
                              mode=active.mode, stats=False, overlays=True, writable=False,
                              version=list(bpy.app.version[:2]), ready=parts.verify(scene, layer),
                              scale=scene.unit_settings.scale_length, parts=parts.inventory())
        print("NT " + json.dumps(reply), flush=True)
    addon.unregister()


if __name__ == "__main__":
    main()
