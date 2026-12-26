"""只给出厂后台实验构造场景。核验器与接入代码分开，独立扫描全部现场对象。"""

from contextlib import contextmanager, nullcontext
from pathlib import Path
from runpy import run_path


def rows(matrix):
    """按值留存矩阵，避免 RNA 引用在动作后返回新值。"""
    return tuple(tuple(row) for row in matrix)


def read_scene(bpy, selection):
    """从当前场景重新枚举身份、原始几何与求值结果，含授权名单外的对象。"""
    ctx = bpy.context
    ctx.view_layer.update()
    graph = ctx.evaluated_depsgraph_get()
    records = {}
    for item in ctx.scene.objects:
        final = item.evaluated_get(graph)
        uid = item.session_uid
        records[uid] = {
            "data": item.data.session_uid if item.data else None,
            "parent": item.parent.session_uid if item.parent else None,
            "inverse": rows(item.matrix_parent_inverse),
            "basis": rows(item.matrix_basis),
            "matrix": rows(item.matrix_world),
            "world": rows(final.matrix_world),
            "local_points": tuple(tuple(v.co) for v in item.data.vertices) if item.type == "MESH" else (),
            "world_points": tuple(tuple(final.matrix_world @ v.co) for v in final.data.vertices)
            if final.type == "MESH" else (),
        }
    for instance in graph.object_instances:
        if instance.is_instance:
            parent = instance.parent.original.session_uid
            detail = (instance.object.original.session_uid, tuple(instance.persistent_id), rows(instance.matrix_world))
            records[parent].setdefault("instances", []).append(detail)
    scene = ctx.scene
    if "witness" in scene:
        records[scene.session_uid] = {"driven": scene.evaluated_get(graph)["witness"]}
    other_layers = tuple((layer.as_pointer(), selection(layer)) for layer in scene.view_layers if layer != ctx.view_layer)
    return (selection(ctx.view_layer), other_layers), records


def difference(before, after):
    """记录有变化的全部列。身份变更不能与同名的另一个对象抵消。"""
    changes = {}
    for uid in sorted(set(before) | set(after)):
        if uid in before and uid in after:
            diff = [key for key, value in before[uid].items() if value != after[uid][key]]
            if diff:
                changes[uid] = diff
        else:
            changes[uid] = ["identity"]
    return changes


def shifted(record, delta):
    """以提交前事实和请求向量推导唯一允许的结果。测试坐标使用二进制精确值。"""
    expected = dict(record)
    for key in ("world", "matrix", "basis"):
        expected[key] = tuple(row[:3] + (row[3] + delta[i],) if i < 3 else row
                              for i, row in enumerate(record[key]))
    expected["world_points"] = tuple(tuple(a + b for a, b in zip(point, delta))
                                     for point in record["world_points"])
    return expected


@contextmanager
def fixture(bpy, choose, swap, *, secondary=None):
    """每例独立创建合成对象。离开时按身份清理本例数据，恢复工具设置。"""
    ctx = bpy.context
    settings = ctx.tool_settings
    flags = {k: getattr(settings, k) for k in ("use_transform_data_origin", "use_proportional_edit_objects", "use_snap")}
    auxiliary = None
    initial = {o.session_uid for o in bpy.data.objects}
    collections = {c.session_uid for c in bpy.data.collections}
    meshes = {m.session_uid for m in bpy.data.meshes}
    try:
        members = []
        for i in range(4):
            mesh = bpy.data.meshes.new("△")
            mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 2, 0)], [], [(0, 1, 2)])
            item = bpy.data.objects.new("试件", mesh)
            ctx.scene.collection.objects.link(item)
            item.location = (5 + i * 2, i, -1)
            members.append(item)
        if swap:
            members.reverse()
        ctx.view_layer.update()
        choose(ctx.view_layer, members[:1])
        ctx.view_layer.update()
        if secondary is not None:
            auxiliary = ctx.scene.view_layers.new("辅助视图")
            auxiliary.update()
            choose(auxiliary, [members[secondary]])
            auxiliary.update()
        yield members
    finally:
        if "witness" in ctx.scene:
            ctx.scene.driver_remove('["witness"]')
            del ctx.scene["witness"]
        # 全局回放可以重建视图层，不能把指针变化解释为新增的测试层。
        if auxiliary is not None and any(layer == auxiliary for layer in ctx.scene.view_layers):
            ctx.scene.view_layers.remove(auxiliary)
        for key, value in flags.items():
            setattr(ctx.tool_settings, key, value)
        for obj in list(bpy.data.objects):
            if obj.session_uid not in initial:
                bpy.data.objects.remove(obj, do_unlink=True)
        for group in list(bpy.data.collections):
            if group.session_uid not in collections:
                bpy.data.collections.remove(group)
        for mesh in list(bpy.data.meshes):
            if mesh.session_uid not in meshes:
                bpy.data.meshes.remove(mesh)
        ctx.view_layer.update()


def configure(bpy, case, members):
    """一次改变一个关系或工具状态。排队后的改动保留为动作前的真实基线。"""
    actor, target, other, extra = members
    if case in ("nested", "instanced"):
        group = bpy.data.collections.new("局部")
        ctx = bpy.context
        ctx.scene.collection.children.link(group)
        group.objects.link(target)
        ctx.scene.collection.objects.unlink(target)
        if case == "instanced":
            instance = bpy.data.objects.new("实例", None)
            instance.instance_type = "COLLECTION"
            instance.instance_collection = group
            ctx.scene.collection.objects.link(instance)
    if case in ("shared", "origin_shared"):
        other.data = target.data
    if case in ("origin", "origin_shared"):
        bpy.context.tool_settings.use_transform_data_origin = True
    elif case in ("proportional", "snap"):
        bpy.context.tool_settings.use_proportional_edit_objects = case == "proportional"
        bpy.context.tool_settings.use_snap = case == "snap"
    elif case == "parent":
        actor.parent = target
    elif case == "chain":
        extra.parent = target
        other.constraints.new("COPY_LOCATION").target = extra
    elif case == "follower":
        other.constraints.new("COPY_LOCATION").target = target
    elif case == "constrained":
        target.constraints.new("COPY_LOCATION").target = other
    elif case in ("driver", "scene_driver", "scene_free"):
        if case == "driver":
            driver = other.driver_add("location", 1).driver
        else:
            scene = bpy.context.scene
            scene["witness"] = 0.0
            driver = scene.driver_add('["witness"]').driver
        driver.type = "AVERAGE"
        variable = driver.variables.new()
        variable.type = "TRANSFORMS"
        variable.targets[0].id = extra if case == "scene_free" else target
        variable.targets[0].transform_type = "LOC_X"
        variable.targets[0].transform_space = "WORLD_SPACE"
    elif case == "locked":
        target.lock_location[0] = True
    elif case == "unrelated":
        actor.location.z += 4
    elif case == "replace_mesh":
        target.data = target.data.copy()
    elif case == "replace_object":
        name = target.name
        clone = target.copy()
        bpy.data.objects.remove(target, do_unlink=True)
        clone.name = name
        bpy.context.scene.collection.objects.link(clone)
        members[1] = clone
    elif case == "edit":
        target.data.vertices[0].co.x += 1
        target.data.update()
    elif case == "transient_move":
        target.location.y += 2
        target.location.y -= 2
    elif case in ("transient_select", "transient_other"):
        change = target if case == "transient_select" else other
        change.select_set(True)
        change.select_set(False)
    elif case == "late_snap":
        bpy.context.tool_settings.use_snap = True
    elif case == "selected":
        target.select_set(True)
    bpy.context.view_layer.update()


def settings(ctx):
    """同步读取主端已有工具开关，避免第二路改变选择以外的共享状态。"""
    state = ctx.tool_settings
    return (state.use_transform_data_origin, state.use_transform_skip_children, state.use_proportional_edit_objects,
            state.use_snap, frozenset(state.snap_elements), state.use_keyframe_insert_auto,
            ctx.scene.transform_orientation_slots[0].type)


def trial(bpy, case, swap, guard, submit, choose, selection, context, check, options=None):
    """先冻结意图，再改变现场。未防护组仅在合成数据上保留直接调用的反例。"""
    ctx = bpy.context
    delta = (-2, 0.5, 1) if swap else (1, -1, 0.25)
    secondary = {"other_view": 1, "other_view_free": 3}.get(case)
    with fixture(bpy, choose, swap, secondary=secondary) as members:
        prepared = {"shared", "nested", "other_view", "other_view_free", "scene_driver", "scene_free",
                    "origin", "origin_shared", "proportional", "snap"}
        if case in prepared:
            configure(bpy, case, members)
        authorized = members[1].session_uid
        refs = ctx.scene.user_of_id(members[1])
        calls = []

        def invoke(target, vector, **options):
            """记录实际调用次数，仅传入请求自己的工具参数。"""
            calls.append(target.session_uid)
            with ctx.temp_override(**context([target])):
                check(bpy.ops.transform.translate.poll(), "原生变换不可用")
                return bpy.ops.transform.translate("EXEC_DEFAULT", value=vector, **options)

        scope = submit.capture(members[1], delta) if guard else nullcontext()
        with scope as request:
            if case not in prepared:
                configure(bpy, case, members)
            prior, before = read_scene(bpy, selection)
            flags = settings(ctx)
            if guard:
                reason, result = submit(request, invoke)
                check(submit(request, invoke) == ("consumed", None), "操作凭据可被重复使用")
            else:
                reason = "options_only" if options else "direct"
                result = invoke(members[1], delta, **(options or {}))
        current, after = read_scene(bpy, selection)
        check(flags == settings(ctx), "工具设置变化 " + case)
        changes = difference(before, after)
        check(prior == current, "真实选区或活动对象改变")
        exact = (authorized in before and after == {**before, authorized: shifted(before[authorized], delta)})
        return dict(case=case, swap=swap, authorized=authorized, calls=calls, reason=reason,
                    status=sorted(result or ()), exact=exact, changes=changes, observed=len(before), delta=delta,
                    actor=prior[0][0], refs=refs, origin=flags[0], proportional=flags[2], snap=flags[3],
                    example=examples(before, after, changes))


def examples(before, after, changes):
    """显示发生变化对象的一个求值顶点和原点。完整检查不依赖此摘要。"""
    def sample(record):
        """取一个便于复核的真实世界坐标。"""
        if "driven" in record:
            return record
        return dict(origin=[row[3] for row in record["world"][:3]],
                    vertex=next(iter(record["world_points"]), None),
                    instance=[tuple(row[3] for row in inst[2][:3]) for inst in record.get("instances", ())])

    return {key: [sample(before[key]), sample(after[key])] for key in changes if key in before and key in after}


def validate(direct, guarded, check):
    """核验器独立对照动作和拒绝依据。正确位移不能抵消目标已被替换或用户已接管。"""
    case = direct["case"]
    collateral = {"instanced", "parent", "follower", "chain", "driver", "origin_shared", "scene_driver"}
    incomplete = {"constrained", "locked", "origin", "replace_object"}
    target = direct["authorized"]
    other = set(direct["changes"]) - {target}
    check(direct["status"] == ["FINISHED"] and len(direct["calls"]) == 1
          and direct["exact"] == (case not in collateral | incomplete), "原生对照变化 " + case)
    check(bool(other) == (case in collateral | {"replace_object"}), "旁观对象变化不符 " + case)
    if case == "parent":
        check(direct["actor"] in other, "主端未随父级移动")
    if case == "scene_driver":
        check(any("driven" in direct["changes"][i] for i in other), "场景驱动遗漏")
    if case == "chain":
        check(len(other) == 2, "未观察到两级关系")
    if case == "instanced":
        check(any("instances" in direct["changes"][i] for i in other), "实例副作用未检出")
    if case == "origin_shared":
        check(any("local_points" in direct["changes"][i] for i in other), "共享网格没有变化")
    refusals = {
        "dependent": {"instanced", "parent", "follower", "chain", "driver", "scene_driver"},
        "object_state": {"constrained", "locked"},
        "tool_state": {"origin", "origin_shared"},
        "changed": {"replace_mesh", "edit"},
        "missing": {"replace_object"},
        "selection": {"selected"},
        "owned": {"other_view"},
        "interrupted": {"transient_move", "transient_select", "transient_other", "late_snap"},
    }
    expected = next((reason for reason, cases in refusals.items() if case in cases), "submitted")
    check(guarded["reason"] == expected, "保护依据变化 " + case)
    if expected == "submitted":
        check(guarded["calls"] == [guarded["authorized"]]
              and guarded["status"] == ["FINISHED"] and guarded["exact"], "授权内平移不符 " + case)
    else:
        check(not guarded["calls"] and not guarded["changes"] and not guarded["status"],
              "冲突未在调用前拦截 " + case)


def verify(bpy, choose, selection, context, check):
    """交换目标和方向重复相同对照，含用户对象及未交给操作器的旁观对象。"""
    controls = ("normal", "unrelated", "shared", "nested", "instanced", "parent", "follower", "chain", "driver",
                "constrained", "locked", "origin", "origin_shared", "proportional",
                "replace_mesh", "replace_object", "edit", "selected", "transient_move", "transient_select",
                "other_view", "other_view_free", "scene_driver", "scene_free", "snap",
                "transient_other", "late_snap")
    entry = run_path(str(Path(__file__).resolve().with_name("impact.py")))
    initial = tuple(bpy.app.handlers.depsgraph_update_post)
    results = []
    with entry["operator"](bpy) as submit:
        previous = tuple(bpy.app.handlers.depsgraph_update_post)
        for swap in (False, True):
            for case in controls:
                direct, checked = (trial(bpy, case, swap, mode, submit, choose, selection, context, check)
                                   for mode in (False, True))
                validate(direct, checked, check)
                check(tuple(bpy.app.handlers.depsgraph_update_post) == previous, "存在残留观察器")
                results.extend((direct, checked))
                if case in ("origin", "origin_shared"):
                    # 同样指定工具参数但去掉场景检查。此负对照仅允许合成数据。
                    options = trial(bpy, case, swap, None, submit, choose, selection, context, check,
                                    entry["translate_options"]())
                    validate(options, checked, check)
                    results.append(options)
    check(tuple(bpy.app.handlers.depsgraph_update_post) == initial, "投递计数器未释放")
    return results
