"""核对注册操作器的真实入栈、拒绝、重做保留和排队中回放。仅用于出厂后台进程。"""

from pathlib import Path
from runpy import run_path


def history(bpy, choose, selection, context, check, entry, inspect, record, reverse):
    """在共享网格的两个对象上交错操作。只显式推入一次基点，不补记工具操作。"""
    ctx, ed = bpy.context, bpy.ops.ed
    mesh = bpy.data.meshes.new("共享")
    mesh.from_pydata([(0, 0, 0), (2, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    ids = []
    for i in range(2):
        item = bpy.data.objects.new("交错", mesh)
        item.location.x = 5 * i
        ctx.scene.collection.objects.link(item)
        ids.append(item.session_uid)
    if reverse:
        ids.reverse()
    ctx.view_layer.update()

    def pair():
        """全局历史可能替换整个场景。每次从当前场景按授权身份重新取对象。"""
        by_id = {o.session_uid: o for o in ctx.scene.objects}
        return [by_id[i] for i in ids]

    choose(ctx.view_layer, pair()[:1])
    ctx.view_layer.update()
    check(ed.undo_push(message="Synthetic baseline") == {"FINISHED"}, "初始化历史失败")
    actor, target = ids
    delta = (-2, 0.5, 1) if reverse else (1, 1, -1)
    user_delta = (0, 3, 0)
    picked, base = inspect["read_scene"](bpy, selection)
    peer = {**base, target: inspect["shifted"](base[target], delta)}
    both = {**peer, actor: inspect["shifted"](base[actor], user_delta)}
    frames = [base, peer, both]
    trace, refused, calls = [], [], []

    def read(index, event, redo):
        """独立比较全部在场对象、选区、原始网格与求值结果，并检验重做是否可用。"""
        current, snapshot = inspect["read_scene"](bpy, selection)
        check(current == picked and snapshot == frames[index] and ed.redo.poll() == redo,
              f"历史状态不符 {event} {index} {record}")
        trace.append(dict(step=event, frame=index, redo=redo,
                          positions=[tuple(o.matrix_world.translation) for o in pair()]))

    def move(item, vector, **params):
        """记录第二路的全部实际平移调用，嵌套原生工具不再独立压栈。"""
        calls.append(item.session_uid)
        with ctx.temp_override(**context([item])):
            return bpy.ops.transform.translate("EXEC_DEFAULT", value=vector, **params)

    def replay(op, index, redo):
        """只在原生入口可用时回放，检查调用后的实际状态。"""
        check(op.poll() and op("EXEC_DEFAULT") == {"FINISHED"}, "历史回放不可用")
        read(index, op.idname(), redo)

    capture = entry["Translation"].capture
    read(0, "baseline", False)
    with entry["operator"](bpy, record=record) as submit:
        def reject(req, expected):
            """拒绝不能进入原生平移工具，更不能在历史中增加空步骤。"""
            reason, status = submit(req, move)
            check(reason == expected and status is None and calls == [target], f"拒绝不符 {reason} {expected}")
            check(submit(req, move) == ("consumed", None), "停止后旧请求仍然有效")
            refused.append(reason)

        with capture(bpy, pair()[1], delta) as req:
            check(submit(req, move) == ("submitted", {"FINISHED"}), "第二路平移未受理")
        read(1, "peer", False)
        check(bpy.ops.transform.translate("EXEC_DEFAULT", True, value=user_delta) == {"FINISHED"},
              "主端平移未受理")
        read(2, "user", False)
        with capture(bpy, pair()[0], delta) as req:
            reject(req, "owned")
        read(2, "refused_owned", False)
        with capture(bpy, pair()[1], (1e-8, 0, 0)) as req:
            reject(req, "precision")
        read(2, "refused_precision", False)
        # 未要求外层入栈时，主端撤销会把前一笔第二路移动一起带走。
        replay(ed.undo, 1 if record else 0, True)
        with capture(bpy, pair()[1], delta) as req:
            reject(req, "redo_pending")
        read(1 if record else 0, "refused_redo_pending", True)
        if record:
            replay(ed.undo, 0, True)
            replay(ed.redo, 1, True)
        replay(ed.redo, 2, False)
        # 已排队的请求即使看到完全相同的最终画面，也必须记住期间发生的回放。
        with capture(bpy, pair()[1], delta) as req:
            replay(ed.undo, 1 if record else 0, True)
            replay(ed.redo, 2, False)
            reject(req, "history_changed")
        read(2, "refused_history_changed", False)
        replay(ed.undo, 1 if record else 0, True)
        replay(ed.redo, 2, False)
    if record:
        # 负对照。裸调用成功且推入一步，实际坐标却保持原样。首次撤销仍然停在原画面。
        with ctx.temp_override(**context(pair()[1:])):
            status = bpy.ops.transform.translate("EXEC_DEFAULT", True, value=(1e-8, 0, 0))
        check(status == {"FINISHED"}, "极小位移对照变化")
        read(2, "raw_no_effect", False)
        replay(ed.undo, 2, True)
        replay(ed.undo, 1, True)
        replay(ed.redo, 2, True)
        replay(ed.redo, 2, False)
    return dict(record=record, reverse=reverse, explicit_pushes=1, trace=trace, refused=refused, calls=calls)


def verify(bpy, choose, selection, context, check):
    """从两个方向比较最外层是否入栈，检查所有临时监听器的释放。"""
    directory = Path(__file__).resolve().parent
    entry = run_path(str(directory / "impact.py"))
    inspect = run_path(str(directory / "impact_cases.py"))
    events = bpy.app.handlers
    hooks = (events.depsgraph_update_post, events.undo_pre, events.redo_pre)
    previous = [tuple(hook) for hook in hooks]
    rows = []
    for reverse in (False, True):
        for record in (False, True):
            rows.append(history(bpy, choose, selection, context, check, entry, inspect, record, reverse))
            check([tuple(hook) for hook in hooks] == previous, "残留历史回放监听器")
    return rows


def first_edit(bpy, choose, selection, context, check, objects):
    """全新后台进程没有显式撤销基点。首次编辑要用真实历史回放确认。"""
    ctx, ed = bpy.context, bpy.ops.ed
    entry = run_path(str(Path(__file__).resolve().with_name("impact.py")))
    choose(ctx.view_layer, objects[:1])
    ctx.view_layer.update()
    uid = objects[1].session_uid

    def read():
        """重新枚举，报告目标是否还存在。"""
        ctx.view_layer.update()
        item = next((item for item in ctx.scene.objects if item.session_uid == uid), None)
        return dict(undo=ed.undo.poll(), redo=ed.redo.poll(), x=item.location.x if item else None)

    def move(item, vector, **params):
        """实验仅调用同一个原生平移。"""
        with ctx.temp_override(**context([item])):
            return bpy.ops.transform.translate("EXEC_DEFAULT", value=vector, **params)

    picked = selection(ctx.view_layer)
    result = dict(before=read())
    with entry["operator"](bpy) as submit:
        with entry["Translation"].capture(bpy, objects[1], (2, 0, 0)) as req:
            reason, status = submit(req, move)
            check(reason == "history_unverified" and status is None and read() == result["before"],
                  "不确定的初始历史没有阻止写入")
            result["refused"] = reason
    # 新进程中显式要求原生操作入栈，未创建基点的初次调用依然不能撤销。
    with ctx.temp_override(**context(objects[1:2])):
        status = bpy.ops.transform.translate("EXEC_DEFAULT", True, value=(2, 0, 0))
    result["unseeded"] = read()
    check(status == {"FINISHED"} and result["unseeded"] == dict(undo=False, redo=False, x=2),
          "冷启动未初始化的对照变化")
    with entry["operator"](bpy, initialize=True) as submit:
        result["seeded"] = read()
        with entry["Translation"].capture(bpy, objects[1], (1, 0, 0)) as req:
            check(submit(req, move) == ("submitted", {"FINISHED"}), "建立基点后的移动不可用")
        result["after"] = read()
        check(result["after"] == dict(undo=True, redo=False, x=3), "操作后没有历史")
        for key, op, restored in (("undo", ed.undo, dict(undo=False, redo=True, x=2)),
                                  ("redo", ed.redo, dict(undo=True, redo=False, x=3))):
            check(op.poll() and op("EXEC_DEFAULT") == {"FINISHED"}, "冷启动后历史不可用")
            result[key] = read()
            check(result[key] == restored and selection(ctx.view_layer) == picked, "首步回放不符")
    return result
