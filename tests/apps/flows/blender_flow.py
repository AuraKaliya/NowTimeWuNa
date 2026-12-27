"""使用真实 Blender 后台进程和独立测试场景验证专业模块，不接触用户桌面。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch
import shutil
import subprocess

from nowtime.adapters.apps.blender import handler
from nowtime.adapters.windows import input_focus
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, DesktopError, Frame, Snapshot


def main():
    """验证真实进程间的读取、修改、撤销、超时及视口状态变化。"""
    tool = shutil.which("blender")
    if not tool:
        raise SystemExit("需要 Blender 5.x")
    script = Path(__file__).resolve().parents[1] / "fixtures/blender_scene.py"
    router = resolve("actions")
    with ExitStack() as stack:
        process = stack.enter_context(subprocess.Popen(
            [tool, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
             "--python", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW))
        stack.callback(lambda: process.terminate() if process.poll() is None else None)
        pool = stack.enter_context(ThreadPoolExecutor(1))
        signals = Queue()

        def listen():
            """只接收专用进程输出的固定测试消息。"""
            for line in process.stdout:
                if line.startswith("FIXTURE "):
                    signals.put(line.strip()[8:])
            signals.put("exit")

        Thread(target=listen, daemon=True).start()
        assert signals.get(timeout=25) == "ready"
        hwnd = process.pid + 410000

        def check(snap):
            """无图形桌面的 Blender 没有原生前台窗口，仅替换这一身份检查。"""
            assert (snap.pid, snap.hwnd) == (process.pid, hwnd) and process.poll() is None

        stack.enter_context(patch.object(handler, "_verify", side_effect=check))
        stack.enter_context(patch.object(handler.foreground, "_target",
                                         side_effect=lambda key: (process.pid, "合成场景") if key == hwnd else (0, "")))
        stack.enter_context(patch.object(input_focus, "current", return_value=input_focus.Routing(1, 0, 0)))
        stack.enter_context(patch.object(input_focus.d, "within", side_effect=lambda a, b: a == b))

        def host(command):
            """驱动一次宿主事件循环。"""
            process.stdin.write(command + "\n")
            process.stdin.flush()
            answer = signals.get(timeout=5)
            assert answer != "exit"
            return answer

        def prepare(text, *, occupied=False):
            """走真实对象发现、中文定稿、预检、认领与重绑。"""
            snap = Snapshot(hwnd, "合成场景", process.pid, (0, 0, 400, 300), (), None, monotonic(),
                            activity=Activity(True, ((hwnd, "前台"),) if occupied else ()))
            snap = replace(snap, capabilities=router.objects.observe(snap))
            f = Frame(1, snap.created, False, None, snap.text, snap, snap.rect, autonomous=True)
            plan = router.resolve_local(f, text)
            assert plan.direct and plan.object_action and router.preview(plan) == (None, "")
            return router.bind(ActionRequest(plan, True), snap)

        def run(text, event=None):
            """确认写入请求已到达后再驱动 Blender 或中止本步。"""
            plug, request = prepare(text)
            stop = Event()
            ctx = ExecutionContext(request.plan.action_id, stop, None)
            if not event:
                return plug.execute(request, ctx)
            sent = Event()
            submit = ctx.before_write

            def notify():
                """只通知测试线程，原有提交判定照常进行。"""
                submit()
                sent.set()

            ctx.before_write = notify
            result = pool.submit(plug.execute, request, ctx)
            if not sent.wait(2):
                result.result(1)
                raise AssertionError("未提交")
            # 等待发布者释放互斥量，避免在写入半途中运行定时器。
            with closing(handler.Channel(process.pid, hwnd)) as bus, bus.locked(250):
                assert bus.read()["request"]["id"] == request.plan.action_id
            if event == "cancel":
                stop.set()
            elif event != "timeout":
                host(event)
            return result.result(3)

        def refuse(text, event):
            """必须阻止目标冲突，不允许自动重试。"""
            try:
                run(text, event)
            except DesktopError:
                return
            raise AssertionError("应当保留现场")

        read, on, off = (handler.Blender.commands[k] for k in (handler.READ, handler.ON, handler.OFF))
        assert "3 个物体" in run(read).message
        assert "编辑" in (host("edit") and run(read).message)
        host("object")
        assert run(on, "tick").effect == "已满足" and host("tick").startswith("1 ")
        assert run(off, "tick").effect == "已满足" and host("tick").startswith("0 ")
        refuse(on, "takeover")
        assert host("release").startswith("0 ")
        refuse(on, "cancel")
        assert host("tick").startswith("0 ")
        refuse(on, "timeout")
        assert host("tick").startswith("0 ")
        refuse(on, "change")
        assert host("tick").startswith("1 ")
        host("readonly")
        refuse(off, "tick")
        assert host("tick").startswith("1 ")
        query = handler.Blender.commands[handler.CHECK]
        refuse(query, None)
        host("check")
        plug, req = prepare(query, occupied=True)
        ctx = ExecutionContext(req.plan.action_id, Event(), None)
        with patch.object(input_focus, "require_background", side_effect=AssertionError("只读检查不应操作窗口")):
            report = plug.execute(req, ctx)
        assert "已指定场景相机" in report.message and "1920 × 1080" in report.message
        assert "共 250 帧" in report.message and report.submission == "未发出"
        assert host("adjust").startswith("1 ")
        try:
            plug.execute(req, ExecutionContext(req.plan.action_id, Event(), None))
        except DesktopError:
            pass
        else:
            raise AssertionError("已换设置，不能返回旧结论")
        plug, req = prepare(query, occupied=True)
        report = plug.execute(req, ExecutionContext(req.plan.action_id, Event(), None))
        assert "未指定场景相机" in report.message and "缩放 50%" in report.message and "共 5 帧" in report.message
        assert "编辑" in run(read).message
        refuse(off, "tick")
        # 出厂场景的立方体由宿主显式示范，真实通道读取，审阅后换边长，核对原立方体未变。
        from nowtime.application.skills.teaching import Lesson
        from nowtime.application.skills.run import Run
        from types import SimpleNamespace
        from nowtime.application.collaboration import Collaboration
        host("model")
        _, req = prepare(read)
        lesson = Lesson(req.plan.snapshot)
        host("example")
        _, req = prepare(read)
        snap = req.plan.snapshot
        lesson.observe(snap)
        draft = lesson.draft()
        assert draft.steps[0].action["size"] == 2
        from nowtime.application.skills.library import Skill, combine
        from nowtime.application.routines import Routine
        check_step = Routine(handler.READ, draft.steps[0].version, draft.steps[0].edition, draft.steps[0].scale, ())
        skill = combine(draft.adjust(snap, "边长4"), Skill("回看", (check_step,)))
        task = Run(skill, skill.match(snap), snap.created, monotonic() + 3)
        local = SimpleNamespace(collaboration=Collaboration(), skill_run=task, closed=Event())
        plan = task.next_plan(local, snap)
        assert plan.action["size"] == 4
        backend, bound = router.bind(ActionRequest(plan, True), snap)
        ctx = ExecutionContext(plan.action_id, Event(), None)
        done = pool.submit(backend.execute, bound, ctx)
        until = monotonic() + 2
        while ctx.submission == "未发出" and not done.done() and monotonic() < until:
            ctx.wait(.01)
        if done.done():
            done.result()
            raise AssertionError("未收到新增请求")
        host("verify-example")
        assert not task.accept(plan, done.result(3))
        _, req = prepare(read)
        observed = req.plan.snapshot
        recheck = task.next_plan(local, observed)
        backend, bound = router.bind(ActionRequest(recheck, True), observed)
        assert task.accept(recheck, backend.execute(bound, ExecutionContext(recheck.action_id, Event(), None)))
        from nowtime.application.skills.discovery import notes
        for command, expected, clue in (
                ("study", (1, 1, 0, 0, None), "只有一个用户"),
                ("linked", (5, 5, 0, 0, None), "共享网格"),
                ("array", (1, 1, 1, 1, 5), "阵列由源物体生成")):
            host(command)
            _, req = prepare(read)
            snap = req.plan.snapshot
            assert snap.capabilities[0].project == expected
            assert clue in notes(snap).steps
        host("deselect")
        _, req = prepare(read)
        assert not req.plan.snapshot.capabilities[0].project
        assert host("end") == "closed"
        assert process.wait(8) == 0
        print("PASS Blender: mode, counts, stats on/off, takeover, cancel, deadline, user edit, read-only render check, example, adjusted dimensions, linked meshes, array, revoked selection")


if __name__ == "__main__":
    main()
