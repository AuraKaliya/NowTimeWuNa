"""单个网格对象原生平移的实验边界。仅限有明确身份和完整读取能力的后台场景。"""

from contextlib import contextmanager
from math import isfinite


def unknown_users(bpy, scene, target):
    """沿公开的反向引用追溯到本场景。仅容许普通集合成员关系。"""
    references = bpy.data.user_map()
    pending = [target]
    visited = set()
    root = scene.collection
    while pending:
        node = pending.pop()
        if node.session_uid in visited:
            continue
        visited.add(node.session_uid)
        users = references.get(node)
        if not users:
            return True
        for user in users:
            # 同一 ID 同时持有成员和驱动引用时，user_map 只返回一个所有者。
            animation = getattr(user, "animation_data", None)
            if animation and any(
                binding.id == node for curve in animation.drivers
                for variable in curve.driver.variables for binding in variable.targets
            ):
                return True
            if user == scene:
                # 嵌套成员可能也有到场景的直接引用。集合实例化则会出现其它反向边。
                if node.id_type == "OBJECT":
                    if scene.objects.get(node.name) != node:
                        return True
                elif node not in root.children_recursive:
                    return True
                continue
            if user.id_type != "COLLECTION":
                # 例如子物体、跟随约束、驱动变量、实例引用或其它场景。
                return True
            pending.append(user)
            members = user.objects if node.id_type == "OBJECT" else user.children
            if members.get(node.name) != node:
                return True
    return False


def signature(item):
    """锁定授权时的网格和几何。此探针逐点比较，不以名称或仅点数代替内容。"""
    mesh = item.data
    return (mesh.session_uid, tuple(tuple(row) for row in item.matrix_world),
            tuple(tuple(vertex.co) for vertex in mesh.vertices),
            tuple(tuple(edge.vertices) for edge in mesh.edges),
            tuple(tuple(face.vertices) for face in mesh.polygons))


def physical_selection(scene):
    """同一对象可能在别的视图层被用户使用。检查物理选择，不借用覆盖上下文。"""
    result = {}
    for layer in scene.view_layers:
        active = layer.objects.active
        chosen = {item.session_uid for item in layer.objects if item.select_get(view_layer=layer)}
        result[layer.as_pointer()] = (active.session_uid if active else None, frozenset(chosen))
    return result


def unsupported(ctx, target):
    """只读当前工具状态，不关闭用户正在用的变换选项。"""
    settings = ctx.tool_settings
    if settings.use_transform_data_origin or settings.use_transform_skip_children or settings.use_keyframe_insert_auto:
        return "tool_state"
    if (ctx.mode != "OBJECT" or target.mode != "OBJECT" or not target.visible_get()
            or target.hide_select or not target.is_editable or target.type != "MESH"
            or target.parent or target.constraints or target.modifiers or target.animation_data
            or target.rigid_body or target.data.shape_keys or target.data.animation_data
            or any(target.lock_location) or target.instance_type != "NONE"):
        return "object_state"
    return ""


def can_move(item, vector):
    """先用宿主向量精度试算，避免非零分量在当前坐标上被完全舍掉而产生空步骤。"""
    from mathutils import Vector

    before = item.matrix_world.translation
    after = before + Vector(vector)
    return all(isfinite(b) and (not delta or a != b) for a, b, delta in zip(before, after, vector))


def translate_options():
    """该次工具调用使用世界坐标，显式关闭吸附与比例编辑。原点模式仍由上游复查。"""
    return dict(orient_type="GLOBAL", snap=False, use_proportional_edit=False, translate_origin=False)


class Translation:
    """一个原生平移请求。只保留值和身份，在调用点重新定位，拒绝同名替换。"""

    def __init__(self, bpy, target, vector):
        """记录一次请求。当下不可用的能力不能因等待时条件变好而自动恢复。"""
        self.api = bpy
        ctx = bpy.context
        self.consumed = self.watching = self.interrupted = self.history_changed = False
        self.vector = tuple(vector)
        self.uid = target.session_uid
        self.scene = ctx.scene.session_uid
        self.layer = ctx.view_layer.as_pointer()
        self.selection = physical_selection(ctx.scene)
        self.invalid = self._refusal(target)
        if not self.invalid:
            self.baseline = signature(target)

    @classmethod
    @contextmanager
    def capture(cls, bpy, target, vector):
        """在同一次同步调用中绑定现场和监听器，离开作用域即失效。"""
        with cls(bpy, target, vector)._observe() as request:
            yield request

    @contextmanager
    def _observe(self):
        """只在手势等待时监听本场景。保守保留合并的选择变化，可能使无关改选也停止。"""
        if self.consumed or self.watching:
            raise RuntimeError("重复登记平移请求")

        def changed(scene, graph):
            """原生更新可能合并。即使恢复了原值，也记住触及目标的通知。"""
            if self.watching and scene.session_uid == self.scene and not self.invalid:
                identities = {self.uid, self.baseline[0], self.scene}
                self.interrupted |= any(item.id.original.session_uid in identities for item in graph.updates)

        def replay(*_):
            """历史回放可能重建视图层，不能依靠恢复后的几何值判断授权仍有效。"""
            self.history_changed = True

        events = self.api.app.handlers
        observers = ((events.depsgraph_update_post, changed), (events.undo_pre, replay), (events.redo_pre, replay))
        try:
            for listeners, callback in observers:
                listeners.append(callback)
            self.watching = True
            yield self
        finally:
            self.consumed = True
            self.watching = False
            for listeners, callback in observers:
                if callback in listeners:
                    listeners.remove(callback)

    def _refusal(self, item):
        """只在已经核验的宿主范围内接受明确的平移，不允许改动当前用户对象。"""
        ctx = self.api.context
        if (not self.api.app.background or self.api.app.version != (5, 2, 5)
                or len(self.vector) != 3 or not all(isfinite(n) for n in self.vector) or not any(self.vector)):
            return "unsupported"
        if self.api.ops.ed.redo.poll():
            return "redo_pending"
        if any(self.uid == active or self.uid in chosen for active, chosen in self.selection.values()):
            return "owned"
        reason = unsupported(ctx, item)
        if reason:
            return reason
        if not can_move(item, self.vector):
            return "precision"
        if unknown_users(self.api, ctx.scene, item):
            return "dependent"
        return ""

    def apply(self, invoke):
        """原生工具只调用一次。返回受理情况，是否达成仍须退出覆盖后独立核验。"""
        if self.consumed:
            return "consumed", None
        self.consumed = True
        if not self.watching:
            return "unobserved", None
        if self.invalid:
            return self.invalid, None
        ctx = self.api.context
        ctx.view_layer.update()
        if self.history_changed:
            return "history_changed", None
        if ctx.scene.session_uid != self.scene or ctx.view_layer.as_pointer() != self.layer:
            return "context", None
        if physical_selection(ctx.scene) != self.selection:
            return "selection", None
        item = next((item for item in ctx.view_layer.objects if item.session_uid == self.uid), None)
        if item is None:
            return "missing", None
        reason = self._refusal(item)
        if reason:
            return reason, None
        if signature(item) != self.baseline:
            return "changed", None
        if self.interrupted:
            return "interrupted", None
        self.watching = False
        return "submitted", invoke(item, self.vector, **translate_options())


@contextmanager
def operator(bpy, *, record=True, initialize=False):
    """在专用后台进程临时提供一次性操作入口。宿主调用只消费已经绑定的请求。"""
    pending = result = None
    ed = bpy.ops.ed
    if initialize:
        # 仅允许受控的全新实验进程主动初始化一次，不能替用户决定增加历史步骤。
        if (not bpy.app.background or bpy.data.filepath or not record or ed.undo.poll() or ed.redo.poll()
                or not ed.undo_push.poll()):
            raise RuntimeError("不能在当前宿主上建立首次撤销基点")
        if ed.undo_push(message="Synthetic baseline") != {"FINISHED"}:
            raise RuntimeError("初始化撤销历史失败")

    class NOWTIMELAB_OT_checked_translate(bpy.types.Operator):
        """只持有执行期间的绑定。空调用、重入和失败不自动重发。"""
        bl_idname = "nowtimelab.checked_translate"
        bl_label = "NowTime Isolated Translate"
        bl_options = {"INTERNAL", "UNDO"}

        def execute(self, context):
            """进入操作器后重新查现场。返回值仅表示操作器调度结果。"""
            nonlocal pending, result
            task, pending = pending, None
            if task is None:
                return {"CANCELLED"}
            request, invoke = task
            result = request.apply(invoke)
            return {"FINISHED"} if result[1] == {"FINISHED"} else {"CANCELLED"}

    running = False

    def submit(request, invoke):
        """禁止另一个请求在同一次进入尚未退出时借用操作器。"""
        nonlocal pending, result, running
        if running:
            return "busy", None
        # 外层调用前检查重做分支，不能靠写入后撤销补救已经被截断的历史。
        if request.consumed:
            return "consumed", None
        if ed.redo.poll():
            request.consumed = True
            return "redo_pending", None
        if record and not initialize and not ed.undo.poll():
            request.consumed = True
            return "history_unverified", None
        running = True
        pending = (request, invoke)
        try:
            # 只给最外层操作器设置是否入栈，内部原生平移使用默认的不重复入栈方式。
            bpy.ops.nowtimelab.checked_translate("EXEC_DEFAULT", record)
            return result or ("unknown", None)
        finally:
            pending = result = None
            running = False

    bpy.utils.register_class(NOWTIMELAB_OT_checked_translate)
    try:
        yield submit
    finally:
        bpy.utils.unregister_class(NOWTIMELAB_OT_checked_translate)
        if NOWTIMELAB_OT_checked_translate.is_registered:
            raise RuntimeError("操作器未注销")
