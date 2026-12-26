"""在已初始化原生历史的后台进程里，分别检查选区证据、观察中断和并发请求。"""

from contextlib import ExitStack, contextmanager
from pathlib import Path
from runpy import run_path


def _bus(bpy, members):
    """先检查通知能否送达。没有正对照时，不能依据零次回调推断选择事件不存在。"""
    bus = bpy.msgbus
    layer = bpy.context.view_layer
    actor, target, other, _ = members
    keys = [(bpy.types.Object, "location"), (bpy.types.ObjectBase, "select"),
            (bpy.types.LayerObjects, "active"), (bpy.types.LayerObjects, "selected")]
    owner, seen = object(), []
    registered = []

    def notify(label):
        """只记录实际进入回调的订阅键。"""
        seen.append(label)

    try:
        for key in keys:
            bus.subscribe_rna(key=key, owner=owner, args=(key[1],), notify=notify)
            registered.append(key[1])
        for key in keys:
            bus.publish_rna(key=key)
        layer.update()
        control = list(seen)
        seen.clear()
        initial = other.location.copy()
        other.location.x += 1
        layer.objects.active = target
        target.select_set(True, view_layer=layer)
        layer.update()
        target.select_set(False, view_layer=layer)
        layer.objects.active = actor
        other.location = initial
        layer.update()
    finally:
        bus.clear_by_owner(owner)
    return dict(registered=registered, published=control, observed=seen, calibrated=set(control) == set(registered))


@contextmanager
def _events(bpy, selection):
    """核验器独立记录宿主每次投递的身份、依赖图标志及其当时可见的物理选择。"""
    trace = []

    def read(scene, graph):
        """读取原始 ID，不通过临时覆盖上下文反推活动对象。"""
        active, picked = selection(bpy.context.view_layer)
        changes = sorted((u.id.original.session_uid, u.id.original.id_type,
                          u.is_updated_transform, u.is_updated_geometry, u.is_updated_shading) for u in graph.updates)
        trace.append(dict(active=active, picked=sorted(picked), changes=changes))

    handlers = bpy.app.handlers.depsgraph_update_post
    handlers.append(read)
    try:
        yield trace
    finally:
        handlers.remove(read)


def _exercise(bpy, actor, item, kind, split, check):
    """触发瞬时修改。现场核验放在动作与恢复之间，不向待执行请求透露判据。"""
    layer = bpy.context.view_layer
    base = item.location.copy()
    for enabled in (True, False):
        if kind in ("active", "both"):
            layer.objects.active = item if enabled else actor
            check(layer.objects.active == (item if enabled else actor), "活动对象未改变")
        if kind in ("selected", "both"):
            item.select_set(enabled, view_layer=layer)
            check(item.select_get(view_layer=layer) == enabled, "物理选中位未改变")
        if kind == "transform":
            item.location.x = base.x + int(enabled)
            check(item.location.x == base.x + int(enabled), "移动未生效")
        if kind == "invert":
            check(bpy.ops.object.select_all("EXEC_DEFAULT", action="INVERT") == {"FINISHED"}
                  and item.select_get(view_layer=layer) == enabled, "原生反选未改变真实选中位")
        if split:
            layer.update()
    layer.update()


def _facts(request):
    """只转述接入层实际看到的信号，不用合成动作标签推断。"""
    return dict(active=request.active_seen, selected=request.selected_seen,
                scene=request.scene_tagged, target=request.target_tagged)


def _inventory(bpy):
    """按对象身份核对每个监听列表，包含已有观察器及其顺序。"""
    hooks = bpy.app.handlers
    return tuple(tuple(getattr(hooks, name)) for name in ("depsgraph_update_post", "undo_pre", "redo_pre"))


def _invoke(bpy, context, calls):
    """所有对照通过同一原生平移路径发布，记录实际进入次数。"""
    def invoke(item, delta, **options):
        calls.append(item.session_uid)
        with bpy.context.temp_override(**context([item])):
            return bpy.ops.transform.translate("EXEC_DEFAULT", value=delta, **options)
    return invoke


def _overlap(bpy, actor, item, witness, split, check):
    """第三个对象出现在回调中时，仍可能同时漏掉另一段已经恢复的改选。"""
    layer = bpy.context.view_layer
    item.select_set(True)
    check(item.select_get(), "同批改选未生效")
    if split:
        layer.update()
    item.select_set(False)
    witness.select_set(True)
    layer.objects.active = witness
    layer.update()
    check(not item.select_get() and witness.select_get(), "旁观对象没有成为可见选区")
    witness.select_set(False)
    layer.objects.active = actor
    layer.update()


def _matrix(bpy, members, inspect, submit, selection, context, check):
    """在同一组对象上分别触碰目标及旁观对象，保持初末物理选区一致。"""
    actor, target, other, witness = members
    delta = (0.5, 0, -1)
    uid = target.session_uid
    records = []
    for kind in ("selected", "active", "both", "transform", "overlap", "invert"):
        for split in (False, True):
            pair = []
            for item in ([target] if kind == "invert" else [target, other]):
                prior, before = inspect["read_scene"](bpy, selection)
                calls = []
                with submit.capture(target, delta) as request:
                    with _events(bpy, selection) as trace:
                        if kind == "overlap":
                            _overlap(bpy, actor, item, witness, split, check)
                        else:
                            _exercise(bpy, actor, item, kind, split, check)
                    seen = _facts(request)
                    reason, result = submit(request, _invoke(bpy, context, calls))
                chosen, after = inspect["read_scene"](bpy, selection)
                allowed = kind == "transform" and item == other
                expected = {**before, uid: inspect["shifted"](before[uid], delta)} if allowed else before
                check(prior == chosen and after == expected, "用户选择或实际几何不符")
                check((reason, result, calls) == (("submitted", {"FINISHED"}, [uid]) if allowed
                      else ("interrupted", None, [])), "场景不确定时未停止，或无关位移被拦截")
                check(trace and seen["active"] == any(step["active"] == uid for step in trace)
                      and seen["selected"] == any(uid in step["picked"] for step in trace), "对目标的信号归属错误")
                pair.append(dict(touched=item.session_uid, trace=trace, seen=seen, reason=reason, calls=calls))
            equal = pair[0]["trace"] == pair[1]["trace"] if len(pair) == 2 else None
            if kind == "invert":
                check(pair[0]["seen"]["selected"] and len(pair[0]["trace"]) == 2, "原生反选正对照无效")
            elif kind == "transform":
                check(not equal and pair[0]["seen"]["target"] and not pair[1]["seen"]["target"],
                      "无法区分不同物体的位置更新")
            else:
                check(equal != split and all(r["seen"]["scene"] for r in pair), "选区投递行为改变，重新评估")
                check(pair[0]["seen"]["active"] == (split and kind in ("active", "both"))
                      and pair[0]["seen"]["selected"] == (split and kind in ("selected", "both", "overlap")),
                      "短暂选区可见性发生变化")
            records.append(dict(kind=kind, split=split, target=uid, equal=equal, trials=pair))
    return records


def _pending(bpy, members, inspect, submit, selection, context, check, shared, user_between):
    """同场景两笔排队移动独立消费。先提交一笔，再核验另一笔是否仍合法。"""
    first, second = members[1], members[1 if shared else 2]
    u, v = first.session_uid, second.session_uid
    step, following = (0, 1, 0), (-2, 0, 0.25)
    ed = bpy.ops.ed
    prior, base = inspect["read_scene"](bpy, selection)
    check(ed.undo_push(message="Synthetic overlap") == {"FINISHED"}, "未建立交错历史基点")
    calls = []
    invoke = _invoke(bpy, context, calls)
    with submit.capture(first, step) as a, submit.capture(second, following) as b:
        reason_a, status_a = submit(a, invoke)
        check(status_a == {"FINISHED"} and reason_a == "submitted", "第一笔未执行")
        after_a = inspect["read_scene"](bpy, selection)
        frame_a = {**base, u: inspect["shifted"](base[u], step)}
        check(after_a == (prior, frame_a), "第一笔影响了其它对象")
        frames = [base, frame_a]
        if user_between:
            # 第二笔仍在等待时，主端直接使用物理选区和原生栈。
            step_user = (1, -2, 0.5)
            actor = members[0].session_uid
            check(bpy.ops.transform.translate("EXEC_DEFAULT", True, value=step_user) == {"FINISHED"}, "主端未受理")
            frames.append({**frame_a, actor: inspect["shifted"](base[actor], step_user)})
            check(inspect["read_scene"](bpy, selection) == (prior, frames[-1]), "主端修改未保留")
        seen = _facts(b)
        reason_b, status_b = submit(b, invoke)
        check(submit(a, invoke) == submit(b, invoke) == ("consumed", None), "一次请求被重复使用")
    if not shared:
        frames.append({**frames[-1], v: inspect["shifted"](base[v], following)})
    check(inspect["read_scene"](bpy, selection) == (prior, frames[-1]), f"第二笔交错结果不符 {reason_b} {seen}")
    check((reason_b, status_b, calls) == (("changed", None, [u]) if shared
          else ("submitted", {"FINISHED"}, [u, v])), "第二笔受理或调用次数不符")
    trace = [len(frames)-1]
    for op, indices in ((ed.undo, range(len(frames)-2, -1, -1)), (ed.redo, range(1, len(frames)))):
        for index in indices:
            check(op.poll() and op("EXEC_DEFAULT") == {"FINISHED"}
                  and inspect["read_scene"](bpy, selection) == (prior, frames[index]), "交错历史回放不符")
            trace.append(index)
    return dict(shared=shared, user_between=user_between, first=u, second=v, reason=reason_b, calls=calls,
                seen=seen, trace=trace)


def _loss(bpy, members, inspect, submit, selection, context, check, handler, restore=False):
    """在两个请求同时等待时仅撤下其中一笔的观察器。确认另一笔无法替代缺失的证据。"""
    target = members[1]
    before = inspect["read_scene"](bpy, selection)
    calls = []
    hooks = getattr(bpy.app.handlers, handler)
    existing = tuple(hooks)
    with submit.capture(target, (1, 0, 0)) as lost:
        observer, = [f for f in hooks if f not in existing]
        with submit.capture(target, (2, 0, 0)) as intact:
            pos = hooks.index(observer)
            hooks.remove(observer)
            _exercise(bpy, members[0], target, "both", True, check)
            if restore:
                hooks.insert(pos, observer)
            invoke = _invoke(bpy, context, calls)
            rejected = submit(lost, invoke)
            peer = submit(intact, invoke)
            check(rejected == ("observer_lost", None) and peer == ("interrupted", None)
                  and intact.active_seen and intact.selected_seen and not calls, "请求借用了其它监听")
            check(submit(lost, invoke) == ("consumed", None), "失效请求仍可重入")
    check(tuple(hooks) == existing and before == inspect["read_scene"](bpy, selection), "观察器或作品未恢复")
    return dict(removed=handler, restored=restore, reason=rejected[0], other=peer[0], calls=calls)


def _lost_history(bpy, members, inspect, submit, selection, context, check):
    """四组观察中断前插入一笔主端命令。拒绝不得产生空步骤。"""
    ed = bpy.ops.ed
    prior, base = inspect["read_scene"](bpy, selection)
    check(ed.undo_push(message="Observer baseline") == {"FINISHED"}, "中断前无法建立历史")
    delta = (0, 0, -0.5)
    actor = members[0].session_uid
    edited = {**base, actor: inspect["shifted"](base[actor], delta)}
    check(bpy.ops.transform.translate("EXEC_DEFAULT", True, value=delta) == {"FINISHED"}
          and inspect["read_scene"](bpy, selection) == (prior, edited), "观察中断前主端命令未生效")
    lost = [_loss(bpy, members, inspect, submit, selection, context, check, hook)
            for hook in ("depsgraph_update_post", "undo_pre", "redo_pre")]
    lost.append(_loss(bpy, members, inspect, submit, selection, context, check,
                      "depsgraph_update_post", restore=True))
    for op, frame in ((ed.undo, base), (ed.redo, edited)):
        check(op.poll() and op("EXEC_DEFAULT") == {"FINISHED"}
              and inspect["read_scene"](bpy, selection) == (prior, frame), "中断留下空步骤或破坏主端历史")
    return lost


def _blind_interval(bpy, entry, members, selection, check):
    """仅观察负对照。计数器和请求同时收不到通知时，即使外部核验器看见中途改选也无法归因。"""
    actor, target = members[:2]
    hooks = bpy.app.handlers.depsgraph_update_post
    original = tuple(hooks)
    with _events(bpy, selection) as trace:
        prior = tuple(hooks)
        with entry["operator"](bpy) as session, session.capture(target, (1, 0, 0)) as request:
            added = [(i, f) for i, f in enumerate(hooks) if f not in prior]
            check(len(added) == 2, "共同丢失对照缺少监听")
            for i, _ in reversed(added):
                hooks.pop(i)
            try:
                _exercise(bpy, actor, target, "both", True, check)
            finally:
                for i, callback in added:
                    hooks.insert(i, callback)
            observed = _facts(request)
            aligned = request._intact()
            # 此对照不提交请求。主动放弃，防止把已知的监视盲区当成写入资格。
    check(tuple(hooks) == original and any(step["active"] == target.session_uid for step in trace)
          and aligned and not any(observed.values()), "重新评估两条路径同时漏收时的覆盖")
    return dict(trace=trace, seen=observed, aligned=aligned, submitted=False)


def _reload(bpy, entry, members, inspect, selection, context, check):
    """故意让请求端晚于宿主退出。重新装载时，即使同一个对象仍在也不能借用旧请求。"""
    prior = _inventory(bpy)
    state = inspect["read_scene"](bpy, selection)
    calls = []
    invoke = _invoke(bpy, context, calls)
    with ExitStack() as caller:
        with entry["operator"](bpy) as old:
            previous = caller.enter_context(old.capture(members[1], (0.5, 0, 0)))
            check(previous.watching and not previous.invalid, "旧请求未成功登记")
        check(_inventory(bpy) == prior and not previous.watching and previous.consumed,
              "卸载后仍有未释放的请求监听")
        with entry["operator"](bpy) as new:
            check(old(previous, invoke) == new(previous, invoke) == ("unbound", None), "旧请求跨代执行")
            with new.capture(members[1], (1, 0, 0)) as current:
                check(current.watching and current._intact(), "重建后的观察未生效")
                check(old(current, invoke) == ("unbound", None), "旧入口能够消费新请求")
    check(not calls and _inventory(bpy) == prior and state == inspect["read_scene"](bpy, selection),
          "装卸影响了用户选择、作品或通知")
    return dict(closed=True, unbound=3, calls=calls)


def verify(bpy, choose, selection, context, check):
    """只运行合成作品。真实历史、目标和观察器均由当前实验进程拥有。"""
    directory = Path(__file__).resolve().parent
    entry = run_path(str(directory / "impact.py"))
    inspect = run_path(str(directory / "impact_cases.py"))
    original = _inventory(bpy)
    runs = []
    with entry["operator"](bpy) as submit:
        registered = _inventory(bpy)
        for reverse in (False, True):
            with inspect["fixture"](bpy, choose, reverse) as members:
                bus = _bus(bpy, members)
                matrix = _matrix(bpy, members, inspect, submit, selection, context, check)
                lost = _lost_history(bpy, members, inspect, submit, selection, context, check)
                runs.append(dict(reverse=reverse, bus=bus, matrix=matrix, lost=lost, pending=[]))
            for shared in (False, True):
                for user_between in (False, True):
                    with inspect["fixture"](bpy, choose, reverse) as members:
                        pending = _pending(bpy, members, inspect, submit, selection, context, check,
                                           shared, user_between)
                        runs[-1]["pending"].append(pending)
            check(_inventory(bpy) == registered, "实验观察器未释放")
    check(_inventory(bpy) == original, "操作器观察器未释放")
    with inspect["fixture"](bpy, choose, False) as members:
        reload = _reload(bpy, entry, members, inspect, selection, context, check)
        blind = _blind_interval(bpy, entry, members, selection, check)
    return dict(runs=runs, reload=reload, blind=blind)
