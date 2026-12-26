"""用真实会话、采样线程、执行器和原话运行一项。面板与定时器由宿主提供，在线模式保留真实模型。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import sys
import traceback
from queue import Queue, Empty
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch, PropertyMock

import win32con as wc

from nowtime.adapters.models import tool_calls
from nowtime.adapters.windows import background
from nowtime.application import coordination
from nowtime.application.actions import dispatch
from nowtime.application.actions.execution import ActionFence
from nowtime.application.conversation import turns
from nowtime.application.modes.standard import LiveLink
from nowtime.application.session import Options, Session
from nowtime.core.observation import DesktopError
from tests.desktop.fixtures.task_host import Interrupted


def location(exc):
    """脱敏异常类别与相对代码位置，不记录异常原文。"""
    cause = exc.__cause__ or exc.__context__ or exc
    return [type(exc).__name__, type(cause).__name__, getattr(cause, "hresult", None),
            *[(Path(x.filename).name, x.lineno) for x in traceback.extract_tb(cause.__traceback__)[-5:]]]


class Turn:
    """分离采样、提交和主线程回调。所有干预都发生在约定的业务事件后。"""

    def __init__(self, case, fixture, source):
        """仅通过已验证的目标建立一次自主操作会话。"""
        self.case, self.fixture = case, fixture
        self.events, self.alarms, self.threads = Queue(), [], []
        self.failed, self.aborted = Event(), Event()
        self.attempts, self.messages, self.proposals = [], [], []
        self.injected = self.reobserved = self.timed_out = False
        self.calls = 0
        self.review_error = self.worker_error = None
        self.paused = False
        self.fault = self.sampling_fault = None
        self.changed_after = 0
        self.native_write = self.paused_object = self.last_error = False
        s = self.session = Session(Options(source, operate=True, autonomous=True), self.notify)
        c = self.c = Mock(session=s, pending=None, working=False, closing=False, near=False, deep=None,
                          modal=None, action_fence=ActionFence(), stop=Event(), busy=False,
                          narrating=False, not_before=0, target=None, reply=None, steps=[], text="", listening=False)
        c.commands.generation = 0
        type(c).generation = PropertyMock(side_effect=lambda: c.commands.generation)
        c.cfg.provider, c.cfg.read_aloud, c.native.call = tool_calls.FLASH, False, None
        c.panel.entry.toPlainText.return_value = ""
        c.panel.add.side_effect = self.message
        c.link = Mock(owner=c, current=s, fail=self.fail)
        c.link.request.side_effect = lambda: LiveLink.request(c.link)
        c.start.side_effect = lambda words: coordination.start(c, words)
        c.analyze.side_effect = lambda: coordination.analyze(c)
        c.cancel.side_effect = lambda: coordination.cancel(c)
        c.hold.side_effect = lambda: coordination.hold(c)
        c.on_message.side_effect = self.receive
        c.auto_step.side_effect = self.auto_step
        c.execute.side_effect = self.execute
        c.work.side_effect = self.work

    def fail(self, *_):
        """采样故障单独记录，不能推断为业务拒绝。"""
        self.sampling_fault = self.sampling_fault or ["控制器观察中断"]
        self.failed.set()
        self.cancel()

    def notify(self, session, kind, value):
        """只保留故障标志，避免记录原始帧与异常内容。"""
        if kind == "error":
            exc = sys.exc_info()[1]
            self.sampling_fault = location(exc) if exc else ["采样超时"]
            self.fail()

    def cancel(self):
        """供输入监测线程置位，禁止后续计时器提交。"""
        self.aborted.set()
        self.c.stop.set()

    def message(self, text, role=None):
        """答复仅在内存中用于判定，不写出原始文本。"""
        if role != "user":
            if role == "hint" and text == "已暂停，可以继续说。":
                self.paused = True
            self.messages.append(text)
            self.last_error = role == "alert"

    @property
    def reply(self):
        """取用户看到的最后一条答复，排除过程提示。"""
        return self.messages[-1] if self.messages else ""

    @property
    def submitted(self):
        """提交许可与实际效果独立判断，可能发出也需防止重发。"""
        return [(p, r) for p, r in self.attempts if r.submission != "未发出"]

    def work(self, job, **options):
        """后台线程只投递事件，所有会话状态在主循环中推进。"""
        token, stop = self.c.generation, self.c.stop

        def worker():
            """工作错误仅经产品错误路径交付，不自动重试。"""
            def post(kind, value):
                self.events.put((token, kind, value))
            try:
                if options.get("always_run") or not stop.is_set():
                    job(stop, post)
            except (DesktopError, ValueError) as exc:
                # 仅保存代码位置和类型，不保存窗口、请求内容或错误原文。
                self.fault = location(exc)
                post("error", str(exc))
            except Exception as exc:
                self.worker_error = type(exc).__name__
                self.fault = location(exc)
                post("error", "工作线程异常，未继续执行。")

        thread = Thread(target=worker, daemon=True)
        self.threads.append(thread)
        thread.start()

    def stream(self, provider, messages, stop):
        """本地规划优先。仅为指定场景注入提议，模型从不接收真实请求。"""
        self.calls += 1
        action = {"type": "done", "text": "请核对结果。"}
        if self.calls == 1 and not self.submitted:
            if self.case.startswith("WEB-"):
                action = self.fixture.proposal(self.session.feed.latest(max_age=1.5).snapshot)
            elif self.case == "WIN-09":
                action = {"type": "click", "x": 920, "y": 900}
            elif self.case == "TASK-01":
                action = {"type": "click", "target": "分类"}
        yield json.dumps(action, ensure_ascii=False)

    def fresh(self, after, accept=lambda frame: True):
        """只在原授权下接受干预完成之后采集的帧。"""
        s = self.session
        s.feed.refresh()
        until = monotonic() + 6
        while monotonic() < until and not self.aborted.is_set():
            self.guard()
            frame = s.feed.latest(max_age=1.5)
            if frame and frame.snapshot and frame.created > after and s.owns(frame.snapshot) and accept(frame):
                return frame
            sleep(.025)
        raise Interrupted("未取得同一来源的新样本")

    def receive(self, token, kind, value):
        """只在实际动作完成后改变测试现场。禁止在没有触发条件时假造冲突。"""
        if kind == "action_result":
            self.attempts.append(value)
        self.guard()
        if token != self.c.generation or self.c.stop.is_set() or self.aborted.is_set():
            return
        if kind == "workflow_pause":
            coordination.direct(self.c, "暂停")
            value.set()
            return
        if kind == "proposal" and hasattr(value, "action_id"):
            self.proposals.append(value)
            if self.case == "WIN-09" and self.injected:
                self.reobserved = value.snapshot.created > self.changed_after
        if kind == "action_result":
            plan, result = value
            if self.case == "WIN-09" and result.recovery and result.submission == "未发出" and not self.injected:
                self.fixture.send("reveal")
                self.injected = True
                self.changed_after = monotonic()
            if not self.injected and result.submission == "已受理" and not result.error:
                if self.case == "COOP-01" and len(self.submitted) == 1:
                    if self.fixture.send("read")["checked"]:
                        self.guard()
                        self.fixture.send("undo")
                        self.injected = True
                if self.case == "WIN-06" and len(self.submitted) == 2:
                    prior = self.fixture.send("read")
                    if prior["expanded"] and prior["scale"] == 20 and not prior["preview"]:
                        self.guard()
                        self.fixture.send("preview")
                        self.injected = True
        coordination.on_message(self.c, token, kind, value)

    def schedule(self, ms, callback):
        """在主线程模拟 GUI 的单次计时器，暂停后仍交付旧回调。"""
        self.alarms.append((monotonic() + ms / 1000, callback))
        if self.case == "COOP-03" and not self.injected and self.c.pending:
            coordination.direct(self.c, "暂停")
            self.injected = True

    def auto_step(self, token, plan):
        """复用面板自动步骤的所有条件，不允许陈旧回调绕过取消。"""
        c = self.c
        self.guard()
        if (c.generation != token or c.pending is not plan or not c.session or c.stop.is_set()
                or c.near or c.modal or self.aborted.is_set()):
            return
        if not self.injected and self.case == "COOP-05":
            self.fixture.switch_selection()
            self.injected = True

            def paused(frame):
                """同一 Blender 授权必须已观察到更高修订且收回原物体的写权限。"""
                return any(old.provider == new.provider == "Blender" and old.identity == new.identity
                           and plan.action["type"] in old.writes and new.revision > old.revision
                           and new.paused and not new.writes for old in plan.snapshot.capabilities
                           for new in frame.snapshot.capabilities)

            self.fresh(monotonic(), paused)
            self.paused_object = True
        if not self.injected and self.case == "COOP-04":
            # 缺帧持续跨越多次 tick，不主动刷新，不替产品等候恢复。
            self.changed_after = monotonic() + .35
            c.execute(automatic=True)
            self.injected = self.session.deferred is not None
            return
        self.guard()
        if not self.aborted.is_set():
            c.execute(automatic=True)

    def execute(self, automatic):
        """在产品实际恢复提交时检查帧的来源和时间，不改变调度。"""
        if self.case == "COOP-04" and self.injected:
            frame = self.session.feed.latest(max_age=1.5)
            self.reobserved = bool(frame and frame.created > self.changed_after and frame.snapshot
                                   and self.session.owns(frame.snapshot))
        dispatch.execute(self.c, automatic)

    def verify_online(self, words):
        """已明确停止时不再联网。其它结果只允许读取原会话的新帧和业务回执。"""
        if self.aborted.is_set() or self.paused:
            return
        planner = self.session.planner
        if not planner.decisions:
            return
        try:
            frame = self.fresh(self.answered)
            # Playwright 专页持有自己的事件循环，联网必须在独立工作线程运行。
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="在线复核") as pool:
                job = pool.submit(planner.review, self.c.cfg.provider, frame, words,
                                  [r for _, r in self.attempts], self.reply, self.aborted)
                try:
                    job.result(timeout=max(0, min(60, self.began + 120 - monotonic())))
                except TimeoutError:
                    self.timed_out = True
                    self.cancel()
                    raise
        except Interrupted:
            raise
        except Exception as exc:
            # 复核服务异常不抹去既有提交，交由独立读回记录失败。
            self.review_error = type(exc).__name__

    def run(self, instruction, guard):
        """以真实原话启动并计时，等待退场与迟到回调。"""
        self.guard = guard
        c = self.c
        self.fresh(monotonic() if c.session.planner else 0)
        self.began = monotonic()
        tick = self.began
        original = background._message

        def send(hwnd, kind, wp, lp):
            """只分类已发往目标窗口的写消息，不记录消息参数。"""
            if kind in (wc.WM_SETTEXT, wc.BM_SETCHECK, wc.WM_COMMAND, wc.EM_SETSEL, wc.WM_LBUTTONDOWN):
                self.native_write = True
            return original(hwnd, kind, wp, lp)

        latest = self.session.feed.latest

        def outage(*args, **kwargs):
            """采样中断后只发布原采样器捕获的真实新帧。"""
            frame = latest(*args, **kwargs)
            return frame if frame and frame.created > self.changed_after else None

        gap = patch.object(self.session.feed, "latest", outage) if self.case == "COOP-04" else nullcontext()
        with (gap, patch.object(coordination, "schedule", self.schedule),
              (nullcontext() if self.session.planner else patch.object(turns.providers, "stream", self.stream)),
              patch.object(background, "_message", send)):
            try:
                guard()
                if self.session.planner:
                    coordination.direct(c, instruction)
                else:
                    coordination.start(c, instruction)
                while c.busy or c.pending or c.working or self.alarms or not self.events.empty():
                    guard()
                    if self.aborted.is_set():
                        break
                    now = monotonic()
                    if now - self.began > 120:
                        self.timed_out = True
                        self.cancel()
                        break
                    if self.alarms and self.alarms[0][0] <= now:
                        self.alarms.pop(0)[1]()
                    if now >= tick and (c.busy or c.pending):
                        LiveLink.tick(c.link)
                        tick = now + .16
                    try:
                        event = self.events.get(timeout=.015)
                    except Empty:
                        continue
                    self.receive(*event)
                self.answered = monotonic()
                sleep(.18)
            finally:
                c.stop.set()
                for thread in self.threads:
                    thread.join(5)
                    if thread.is_alive():
                        raise Interrupted("工作线程未退出")
                # 输入监测可能早于主循环触发中止。保留迟到的提交证据，不再推进计划。
                while not self.events.empty():
                    _, kind, value = self.events.get_nowait()
                    if kind == "action_result":
                        self.attempts.append(value)
                if not c.action_fence.released.is_set() or self.failed.is_set():
                    raise Interrupted("采样失败或仍有在途动作")


@contextmanager
def observe(case, fixture, source):
    """采样器退出后才可关闭窗口或移除专用显示器边界。"""
    turn = Turn(case, fixture, source)
    try:
        turn.session.start()
        yield turn
    finally:
        turn.cancel()
        turn.session.close()
        if not turn.session.feed.wait_closed(5):
            raise Interrupted("采样器未退出")
