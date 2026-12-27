"""本机静态读取单个 OBJ 基础形体。忽略材质路径与名称，不加载依赖或运行宿主脚本。"""

from types import SimpleNamespace as Part

from nowtime.adapters.apps.blender.nowtime_blender import example_geometry
from nowtime.adapters.apps.blender import modeling
from nowtime.core.observation import DesktopError


def read_obj(data):
    """限制顶点、面和索引后，沿用示范入口的几何识别和拓扑核对。"""
    points, faces, edges = [], [], set()
    for row in data.decode("utf-8-sig").splitlines():
        fields = row.partition("#")[0].split()
        if not fields:
            continue
        tag, values = fields[0], fields[1:]
        if tag == "v" and len(values) == 3 and len(points) < 482:
            points.append(Part(co=tuple(map(float,values))))
        elif tag == "f" and 3 <= len(values) <= 128 and len(faces) < 512:
            ids = [int(v.split("/")[0]) for v in values]
            face = tuple(x-1 if x>0 else len(points)+x for x in ids)
            if len(set(face)) != len(face) or any(not 0 <= x < len(points) for x in face):
                raise DesktopError("网格索引无效。")
            faces.append(Part(vertices=face))
            edges.update(frozenset((v,face[i-1])) for i,v in enumerate(face))
        elif tag not in ("vt","vn","o","s","g","mtllib","usemtl"):
            raise DesktopError("只支持原点居中、Z 轴朝上的单个标准 OBJ 形体。")
    mesh = Part(vertices=points, polygons=faces, edges=[Part(vertices=e) for e in edges],shape_keys=None)
    spec = example_geometry(Part(type="MESH",mode="OBJECT",modifiers=(),parent=None,constraints=(),
                                 rotation_mode="XYZ",rotation_euler=(0,0,0),scale=(1,1,1),data=mesh,
                                 animation_data=None,library=None))
    label = modeling.label({"type":"app_blender_"+spec.pop("shape"),**spec})
    return dict(name=label.split("，")[0]+"参数参考", category="基础建模", purpose="按样例的局部几何尺寸建立新物体。",
                steps="确认场景单位与 3D 游标位置。\n创建"+label+"。",check="核对新增数量、局部尺寸及原对象。",
                limits="OBJ 不包含可靠物理单位。数值为源模型局部坐标，使用前核实比例。")
