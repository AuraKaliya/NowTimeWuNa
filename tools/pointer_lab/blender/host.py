"""只在独立 Blender 出厂后台进程内操作合成网格。保留会命错对象的原生反例。"""

import json
import os
from pathlib import Path
from runpy import run_path
import sys


def check(ok, detail):
    """未得到确切的对象、选择及位置证据时停止实验。"""
    if not ok:
        raise RuntimeError(detail)


def choose(layer, targets):
    """只在指定视图层布置测试选区。实际目标用对象身份识别。"""
    for obj in layer.objects:
        obj.select_set(obj in targets, view_layer=layer)
    layer.objects.active = targets[0]


def selection(layer):
    """从原生视图层读取真实活动对象与选中位，独立于 Python 上下文覆盖。"""
    return (layer.objects.active.session_uid,
            frozenset(obj.session_uid for obj in layer.objects if obj.select_get(view_layer=layer)))


def geometry(objects):
    """读取实际世界坐标和缩放，不拿操作器的返回值当作位移。"""
    return tuple((tuple(o.matrix_world.translation), tuple(o.matrix_world.to_scale())) for o in objects)


def context(targets, layer=None):
    """向公开接口提供对象集合与活动对象。视图层单独检验。"""
    members = dict(object=targets[0], active_object=targets[0],
                   selected_objects=list(targets), selected_editable_objects=list(targets))
    if layer is not None:
        members["view_layer"] = layer
    return members


def test_operator(bpy, objects):
    """临时注册官方操作器，检测排队与调用之间的接管。操作器不接收测试场景名或判据。"""
    ctx, main = bpy.context, bpy.context.view_layer
    peer = objects[1::2]
    layers = list(ctx.scene.view_layers.keys())
    check(len(layers) == 1, "操作器实验需要同一原始视图层")
    pending = None
    observations = {}

    def snapshot():
        """固化真实选区、活动对象及目标身份与位置。"""
        return selection(main), tuple(o.session_uid for o in peer), geometry(peer)

    def changed(scene, graph):
        """只在任务等待时累积宿主发出的信号，不把全局更新都归因于目标。"""
        if pending is None or scene != ctx.scene:
            return
        pending["callbacks"] += 1
        pending["scene_seen"] |= any(item.id.original == scene for item in graph.updates)
        selected, identities, _ = pending["start"]
        pending["selection_seen"] |= selection(main) != selected
        pending["position_seen"] |= any(
            item.is_updated_transform and item.id.original.session_uid in identities for item in graph.updates)

    class NOWTIMELAB_OT_translate(bpy.types.Operator):
        """只接受本进程内部登记的一次性手势。"""
        bl_idname = "nowtimelab.translate"
        bl_label = "NowTime Background Probe"
        bl_options = {"INTERNAL"}

        def execute(self, context_arg):
            """取走任务后再调用宿主，避免自身变换或重复回调误认作外部接管。"""
            nonlocal pending
            task, pending = pending, None
            if (not task or not bpy.app.background or context_arg.view_layer != main
                    or task["position_seen"] or task["selection_seen"] or snapshot() != task["start"]
                    or (task["strict"] and task["scene_seen"])):
                return {"CANCELLED"}
            with context_arg.temp_override(**context(peer)):
                return bpy.ops.transform.translate("EXEC_DEFAULT", value=(1, 0, 0))

    handlers = bpy.app.handlers.depsgraph_update_post
    bpy.utils.register_class(NOWTIMELAB_OT_translate)
    handlers.append(changed)
    try:
        for kind in ("idle", "disjoint", "position", "selection", "position_batch",
                     "selection_batch", "selection_batch_strict", "unrelated_selection_strict"):
            choose(main, objects[::2])
            main.update()
            task = pending = dict(start=snapshot(), callbacks=0, position_seen=False, selection_seen=False,
                                  scene_seen=False, strict=kind != "selection_batch")
            if kind == "disjoint":
                objects[0].location.y += 1
            elif kind.startswith("position"):
                peer[-1].location.x += 7
                if kind == "position":
                    main.update()
                peer[-1].location.x -= 7
            elif "selection" in kind:
                obj = objects[2] if kind == "unrelated_selection_strict" else peer[-1]
                initial = obj.select_get(view_layer=main)
                obj.select_set(not initial, view_layer=main)
                if kind == "selection":
                    main.update()
                obj.select_set(initial, view_layer=main)
            main.update()
            check(task["start"] == snapshot(), "接管后原值尚未恢复")
            before = geometry(objects)
            status = bpy.ops.nowtimelab.translate("EXEC_DEFAULT")
            main.update()
            moved = status == {"FINISHED"}
            expected = tuple(((x + int(moved and obj in peer), y, z), scale)
                             for obj, ((x, y, z), scale) in zip(objects, before))
            check(pending is None and status in ({"FINISHED"}, {"CANCELLED"}) and geometry(objects) == expected
                  and selection(main) == task["start"][0] and list(ctx.scene.view_layers.keys()) == layers,
                  "操作器回执与真实原生对象、选择或视图层不符")
            del task["start"]
            takeover = kind.startswith(("selection", "position"))
            observations[kind] = dict(**task, moved=moved, missed=moved and takeover,
                                      false_stop=not moved and not takeover)
    finally:
        handlers.remove(changed)
        bpy.utils.unregister_class(NOWTIMELAB_OT_translate)
    check(not NOWTIMELAB_OT_translate.is_registered and changed not in handlers, "实验组件未注销")
    check({k for k, row in observations.items() if row["moved"]} == {"idle", "disjoint", "selection_batch"}
          and observations["selection_batch"]["missed"] and observations["unrelated_selection_strict"]["false_stop"]
          and observations["position_batch"]["position_seen"] and observations["selection"]["selection_seen"]
          and all(observations[k]["scene_seen"] and not observations[k]["selection_seen"]
                  for k in ("selection_batch", "selection_batch_strict", "unrelated_selection_strict")),
          "重验后接管信号不同，需重审正反例")
    return observations


def test_matrix(bpy, objects):
    """固定输入，改变唯一的上下文路径。刻意让部分路径暴露错投，只用本进程的合成对象。"""
    ctx, main = bpy.context, bpy.context.view_layer
    owner, peer = objects[::2], objects[1::2]
    choose(main, owner)
    initial = selection(main)
    other = None
    records = {}
    untouched = [obj for obj in ctx.scene.objects if obj not in objects]
    control = geometry(untouched)
    samples = []

    def observe(*_):
        """在宿主更新回调内采样原生选择，避免只检查退出后的恢复。"""
        samples.append(selection(main) == initial and ctx.window.view_layer == main)

    handlers = bpy.app.handlers.depsgraph_update_post
    handlers.append(observe)
    try:
        for route in ("single", "layer", "combined"):
            if route == "layer":
                other = ctx.scene.view_layers.new("ProbeLayer")
                other.update()
                choose(other, peer)
                other_initial = selection(other)
            override = dict(view_layer=other) if route == "layer" else context(peer, other)
            records[route] = {}
            for name, op, params in (
                ("translate", bpy.ops.transform.translate, {"value": (4, 0, 0)}),
                ("resize", bpy.ops.transform.resize, {"value": (2, 2, 2)}),
                ("location_clear", bpy.ops.object.location_clear, {}),
            ):
                for i, obj in enumerate(objects):
                    obj.location, obj.scale = (2 + i * 4, 3, 1), (1, 1, 1)
                main.update()
                if other:
                    other.update()
                before = geometry(objects)
                offset = len(samples)
                with ctx.temp_override(**override):
                    reported_peer = set(ctx.selected_objects) == set(peer) and ctx.active_object == peer[0]
                    check(op.poll(), "后台工具不可用")
                    status = op("EXEC_DEFAULT", **params)
                main.update()
                after = geometry(objects)
                check(status == {"FINISHED"} and selection(main) == initial and ctx.window.view_layer == main
                      and ctx.active_object == owner[0] and set(ctx.selected_objects) == set(owner)
                      and (not other or selection(other) == other_initial), "原生工具或主端选择异常")
                check(len(samples) > offset and geometry(untouched) == control, "没有宿主回调或无关对象发生变化")
                changed = [o for i, o in enumerate(objects) if before[i] != after[i]]
                check(changed in (peer, owner), "发生未覆盖的部分写入")
                midpoint = sum(before[objects.index(o)][0][0] for o in changed) / len(changed)
                for obj in changed:
                    i = objects.index(obj)
                    x, y, z = before[i][0]
                    target = {"translate": ((x + 4, y, z), (1, 1, 1)),
                              "location_clear": ((0, 0, 0), (1, 1, 1)),
                              "resize": ((midpoint + 2 * (x - midpoint), y, z), (2, 2, 2))}[name]
                    check(after[i] == target, "原生位移或缩放不符合输入")
                records[route][name] = dict(reported_peer=reported_peer,
                                            actual="peer" if changed == peer else "primary",
                                            before=before, after=after, callbacks=len(samples) - offset)
        check(samples and all(samples), "宿主回调观察到主端选区串扰")
    finally:
        handlers.remove(observe)
        if other:
            ctx.scene.view_layers.remove(other)
    return records


def test_takeover(bpy, objects):
    """提交前核查只适用于本夹具的对象身份、位置与主端选择。拒绝已被用户改动的整组。"""
    ctx, main = bpy.context, bpy.context.view_layer
    peer = objects[1::2]

    def ticket():
        """在队列前后核查原生目标集合及当前版本。"""
        return (selection(main), tuple(o.session_uid for o in peer), geometry(peer))

    rejected = []
    for kind in ("selection", "position", "disjoint"):
        choose(main, objects[::2])
        main.update()
        old = ticket()
        if kind == "selection":
            peer[-1].select_set(True, view_layer=main)
        elif kind == "position":
            peer[-1].location.y += 11
        else:
            objects[0].location.y += 7
        main.update()
        before = geometry(objects)
        if old != ticket():
            rejected.append(kind)
        else:
            with ctx.temp_override(**context(peer)):
                bpy.ops.transform.translate("EXEC_DEFAULT", value=(3, 0, 0))
        main.update()
        expected = tuple(((x + (3 if kind == "disjoint" and obj in peer else 0), y, z), scale)
                         for obj, ((x, y, z), scale) in zip(objects, before))
        check(expected == geometry(objects), "接管保护或无关对象继续操作失败")
    choose(main, objects[::2])
    return rejected


def test_history(bpy, objects):
    """在后台显式初始化全局撤销。每次回放后重取对象，不持有失效 RNA 引用。"""
    ctx, ed = bpy.context, bpy.ops.ed
    names = [obj.name for obj in objects]
    users = selection(ctx.view_layer)
    initial_layers = list(ctx.scene.view_layers.keys())
    ctx.view_layer.update()

    def state():
        """从当前文档重新取得测试对象并核验物理选择。"""
        ctx.view_layer.update()
        check(selection(ctx.view_layer) == users and list(ctx.scene.view_layers.keys()) == initial_layers,
              "历史回放改变用户选择或留下视图层")
        return geometry([ctx.scene.objects[name] for name in names])

    result = dict(default_undo=ed.undo.poll(), explicit_push=ed.undo_push.poll(), verified=False)
    if not result["explicit_push"]:
        return result
    frames = [state()]
    for actor in ("baseline", "peer", "primary"):
        if actor != "baseline":
            peer = actor == "peer"
            # 额外视图层属于作品。先退出覆盖、移除临时层，再建立原生历史点。
            layer = ctx.scene.view_layers.new("HistoryProbe") if peer else None
            try:
                if layer:
                    layer.update()
                    choose(layer, objects[1::2])
                with ctx.temp_override(**(context(objects[1::2], layer) if peer else {})):
                    check(bpy.ops.transform.translate.poll(), "后台移动不可用")
                    bpy.ops.transform.translate("EXEC_DEFAULT", value=(1, 0, 0))
            finally:
                if layer:
                    ctx.scene.view_layers.remove(layer)
            after = state()
            expected = [((x + int(i % 2 == int(peer)), y, z), scale)
                        for i, ((x, y, z), scale) in enumerate(frames[-1])]
            check(tuple(expected) == after, "历史记录前实际对象不符")
            frames.append(after)
        check(ed.undo_push.poll() and ed.undo_push(message=actor) == {"FINISHED"}, "撤销基点不可用")
    trace = [2]
    for op, index in ((ed.undo, 1), (ed.undo, 0), (ed.redo, 1), (ed.redo, 2)):
        if not op.poll():
            result.update(trace=trace)
            return result
        check(op("EXEC_DEFAULT") == {"FINISHED"} and state() == frames[index], "全局历史回放不符")
        trace.append(index)
    result.update(verified=True, frames=frames, trace=trace, layers_preserved=True)
    return result


def probe():
    """拒绝前台、用户文件、非出厂配置与未核实版本。仅在内存中新建合成对象。"""
    import bpy

    flags = {"--background", "--factory-startup", "--disable-autoexec", "--offline-mode"}
    check(bpy.app.background and flags <= set(sys.argv) and not bpy.app.online_access
          and not bpy.data.filepath and bpy.context.mode == "OBJECT"
          and bpy.app.version == (5, 2, 5)
          and Path(os.environ["BLENDER_USER_CONFIG"]).resolve() == Path.cwd()
          and Path.cwd() == Path(__file__).resolve().parents[3] / "build" / "tmp" / "pointer-lab-blender",
          "不符合独立后台实验条件")
    scene = bpy.context.scene
    objects = []
    for name in ("Alpha", "石墨", "sheet 7", "δ"):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new(name, mesh)
        scene.collection.objects.link(obj)
        objects.append(obj)
    bpy.context.view_layer.update()
    directory = Path(__file__).resolve().parent
    if sys.argv[-2:] == ["--", "cold-undo"]:
        first_edit = run_path(str(directory / "history_cases.py"))["first_edit"]
        return first_edit(bpy, choose, selection, context, check, objects)
    count = len(scene.view_layers)
    operator = test_operator(bpy, objects)
    matrix = [test_matrix(bpy, order) for order in (objects, list(reversed(objects)))]
    check(len(scene.view_layers) == count, "临时视图层未回收")
    correct = {key: sum(row["actual"] == "peer" for trial in matrix for row in trial[key].values())
               for key in matrix[0]}
    controls = {"single": {"translate", "resize"}, "layer": {"location_clear"},
                "combined": {"translate", "resize", "location_clear"}}
    for trial in matrix:
        for route, names in controls.items():
            observed = {k for k, row in trial[route].items() if row["actual"] == "peer"}
            check(observed == names, "原生路由行为改变，须逐项复核")
    conflicts = test_takeover(bpy, objects)
    history = test_history(bpy, objects)
    # 全局撤销会替换对象实例。后续实验从当前场景重新获取全部对象。
    impact = run_path(str(directory / "impact_cases.py"))["verify"](bpy, choose, selection, context, check)
    public_history = run_path(str(directory / "history_cases.py"))["verify"](bpy, choose, selection, context, check)
    signals = run_path(str(directory / "selection_cases.py"))["verify"](bpy, choose, selection, context, check)
    return dict(version=bpy.app.version_string, build=bpy.app.build_hash.decode(), background=bpy.app.background,
                routes=matrix, operator=operator, correct=correct, conflicts=conflicts, disjoint=True, history=history,
                impact=impact, public_history=public_history, signals=signals)


if __name__ == "__main__":
    print("POINTER_HOST", json.dumps(probe()), flush=True)
