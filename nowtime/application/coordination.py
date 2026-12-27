"""会话轮次的开始、中止、动作回执和结束，只通过宿主提供的能力更新视图。"""

import threading
from time import monotonic

from nowtime.application.actions import dispatch as operations
from nowtime.application.actions import worklist
from nowtime.application.conversation import turns
from nowtime.application.ports.runtime import schedule
from nowtime.application import session as realtime
from nowtime.application import collaboration, routines
from nowtime.application.skills import review as skill_review
from nowtime.core.observation import DesktopError


def local_answer(self, text):
    """仅解析本地管理口令，未命中时交给原会话入口。"""
    session = self.session
    if not session or not session.options.autonomous:
        return None
    if text.strip().rstrip("？?。") in ("查看工程关联", "分析当前工程", "查看关联影响"):
        from nowtime.application.skills import discovery, run
        try:
            return discovery.notes(run.current(self)).text()
        except DesktopError as exc:
            return str(exc)
    if text.strip().rstrip("？?。") in ("当前软件能做什么", "查看软件能力"):
        frame = session.feed.latest(max_age=1.5)
        if not frame or not frame.snapshot or not session.owns(frame.snapshot):
            return "正在等待当前共享画面，暂时无法核实软件能力。"
        from nowtime.application.skills.discovery import profile
        return profile(self, frame.snapshot)
    return routines.manage(self, text) or session.collaboration.local(text)


def quick(self, facts, text):
    """菜单操作绑定打开菜单时的共享。只读回查不会打断执行、清空草稿或发送模型请求。"""
    if (self.closing or not self.session or self.session.collaboration is not facts
            or self.session.closed.is_set() or not self.session.options.autonomous):
        return
    if text in ("我来教你", "结束示范", "放弃示范"):
        from nowtime.application.skills.teaching import command
        command(self, text)
        return
    if getattr(self.session, "lesson", None) is not None:
        self.panel.add("请先结束或放弃本次示范。", "hint")
        return
    if text == "整理工程经验":
        from nowtime.application.skills import discovery, run
        try:
            self.open_references(suggested=discovery.notes(run.current(self)))
        except DesktopError as exc:
            self.panel.add(str(exc), "hint")
        return
    if text == "资料学习":
        self.open_references()
        return
    if text not in ("查看任务进度", "查看软件能力", "查看常用流程", "记住这次流程", "专业技能库", "切换本次提前滚动"):
        return
    if text == "专业技能库":
        self.open_skills()
        return
    if text == "切换本次提前滚动":
        if self.near or self.busy or self.working or self.pending:
            self.panel.add("请等当前语句和操作结束后切换。", "hint")
            return
        self.panel.add(self.session.navigation.toggle(self.session), "hint")
        return
    if answer := local_answer(self, text):
        self.panel.add(answer, "hint")


def _reference_request(owner, text):
    """资料查询留在本机。"""
    from nowtime.application.skills.references import answer
    return answer(owner, text)


def _skill_request(owner, text):
    """仅在正式指令中提供本地技能检索入口。"""
    from nowtime.application.skills.requests import handle
    return handle(owner, text)


def direct(self, text):
    """处理暂停、改口与正式指令。"""
    intent = realtime.command(text)
    if self.session and getattr(self.session, "lesson", None) is not None:
        from nowtime.application.skills.teaching import Lesson, command
        if isinstance(self.session.lesson, Lesson) and intent != "end":
            if intent == "hold":
                command(self, "放弃示范")
            else:
                self.panel.add("示范中，未提交指令。请先在任务菜单结束或放弃示范。", "hint")
            return
    if self.session and getattr(self.session, "navigation", None) and self.session.navigation.attempt:
        if intent == "direct":
            text = self.session.navigation.finish(self, text)
            if not text:
                return
            intent = realtime.command(text)
        else:
            self.session.navigation.reset()
    if self.deep and self.stop.is_set() and (self.busy or self.working or self.pending):
        # A weak final can cancel an action before a queued onset/partial
        # ever runs. Clear its UI even for an out-of-band command.
        self.hold()
    if intent == "end":
        self.disarm()
    elif intent == "hold":
        if self.deep and self.deep.analysis:
            self.deep.analysis.cancel()
        self.hold()
        self.panel.add("已暂停，可以继续说。", "hint")
    elif not self.native.call and _reference_request(self, text):
        return
    elif answer := local_answer(self, text):
        if self.working or self.busy or self.pending or self.native.call:
            self.hold()
        self.panel.add(text, "user")
        self.panel.add(answer)
        self.refresh()
    elif self.native.call:
        self.native.typed(text)
    elif self.session and self.session.options.autonomous and _skill_request(self, text):
        return
    elif self.deep and self.deep.analysis and self.deep.analysis.handle(text):
        return
    else:
        if self.busy or self.pending:
            self.hold()
        self.start(text)

def hold(self):
    """撤销本轮并保留共享范围。"""
    if self.native.call:
        self.native.abort(manual=True)
        return
    # Interrupting a turn must not revoke the user's selected source, nor
    # implicitly authorize a replacement action.
    target = self.target
    if self.session:
        self.session.pause(self.steps, self.working, self.pending, self.text)
        self.session.after = monotonic()
    elif self.busy and self.question:
        if target:
            self.single_correction = self.question[-800:]
        elif self.reply:
            self.history += [
                {"role": "user", "content": self.question},
                {"role": "assistant", "content": self.text[:800] + "（被打断，按新指令继续）"},
            ]
            self.history = self.history[-16:]
    self.cancel()
    if target:
        self.target = target
        self.label_target()
        self.refresh()

def cancel(self):
    """终止当前工作并使旧回调失效。"""
    # Discard late callbacks even when HTTP has already emitted the next chunk.
    self.stop.set()
    if self.session:
        skill_review.finish(self, "cancel")
        self.session.visual_mark = None
        self.session.deferred = None
        self.session.worklist = None
        self.session.skill_run = None
        self.session.review = None
    self.commands.generation += 1
    if self.deep:
        self.deep.cancel()
    if self.reply and not self.text:
        self.reply.setText("已停止。")
    self.reply = None
    self.busy = False
    self.activity = ""
    self.target = self.pending = None
    self.panel.target.setText(" ")
    self.panel.target.setToolTip("取消窗口共享")
    self.steps = []
    self.panel.close_plan()
    self.panel.partial.hide()
    self.panel.virtual_cursor(None, "")
    if self.working:
        self.working = False
        self.restore_windows()
    self.refresh()

def start(self, text):
    """开始一轮正式对话或桌面操作。"""
    if self.working or self.pending:
        return
    target = self.target
    self.cancel()
    self.stop = threading.Event()
    self.busy = True
    self.target = target
    if target:
        self.label_target()
    self.question = text
    self.panel.add(text, "user")
    self.text = ""
    if self.session:
        self.session.begin(text)
        if not self.session.options.operate and not self.session.options.deep:
            self.reply = self.panel.add("…")
        self.analyze()
    elif target:
        if self.single_correction:
            self.question = (
                "之前的任务已中断，请以最新指令为准，重新检查状态。原要求："
                + self.single_correction
                + "。最新指令："
                + text
            )
            self.single_correction = ""
        self.analyze()
    else:
        self.activity = "正在想…"
        self.reply = self.panel.add("…")
        self.refresh()
        messages = turns.conversation(self.cfg.name, self.history, text)
        provider = self.cfg.provider
        self.work(lambda stop, post: turns.chat(provider, messages, stop, post))

def analyze(self):
    """按作用范围发起分析。"""
    self.activity = "正在读取窗口…"
    self.refresh()
    if self.session:
        self.link.request()
        return
    args = self.cfg.provider, self.target, self.question, self.steps.copy()
    self.work(lambda stop, post: turns.plan(*args, stop, post))

def _mark(self, active, location, frame):
    """候选只留在本次预览，换帧、换轮、结束共享或超时任一发生即撤销。"""
    token = self.generation
    active.visual_mark = frame
    self.panel.virtual_cursor(location, "候选位置")

    def expire():
        """迟到的清除任务不得覆盖新标记。"""
        if self.session is active and self.generation == token:
            active.visual_mark = None
            self.panel.virtual_cursor(None, "")

    schedule(3500, expire)


def on_message(self, token, kind, value):
    """按代次核对工作结果并决定是否继续。"""
    if self.closing or token != self.generation or self.stop.is_set():
        return
    outcome = None
    remember_outcome = False
    if kind == "proposal" and isinstance(value, worklist.Worklist):
        if not operations.autonomous(self) or self.native.call or self.session.worklist:
            return
        self.session.worklist = value
        worklist.advance(self, self.session.feed.latest(max_age=1.5), monotonic())
        return
    if kind == "check_activity":
        try:
            collaboration.recheck(self)
            return
        except DesktopError as exc:
            kind, value = "error", str(exc)
    if kind == "read_marker":
        active = self.session
        if not active or not active.source or not active.source.vision:
            return
        from nowtime.application.conversation.locate import matches
        note, location, frame = value
        now = active.feed.latest(max_age=1.5)
        if location and not matches(frame, now):
            note, location = "画面已经变化，请重新定位。", None
        if not active.options.operate:
            self.on_message(token, "chunk", note)
            self.on_message(token, "finish", note)
        else:
            self.on_message(token, "result", note)
        if location and self.session is active:
            _mark(self, active, location, frame)
        return
    if kind in ("visual_pointer", "visual_result"):
        if not self.session or not getattr(self.session.options, "visual_explore", False):
            return
        if kind == "visual_pointer":
            if value:
                self.panel.virtual_cursor(value.preview, "正在核对视觉操作")
                self.panel.show_pointer(value)
            else:
                self.panel.virtual_cursor(None, "")
            return
        # 只读结果只标在预览内。下一轮或停止共享时，旧定时器无权清除新标记。
        from nowtime.application.conversation.locate import matches
        note, location, frame = value
        active = self.session
        self.on_message(token, "result", note)
        if self.session is active:
            current = active.feed.latest(max_age=1.5)
            if frame and matches(frame, current):
                _mark(self, active, location, current)
        return
    if kind == "pointer":
        if self.working:
            self.panel.show_pointer(value)
        return
    if kind == "action_result":
        item, result = value
        if result is not self.action_fence.last or result.action_id != item.action_id or not self.working:
            return
        self.working = False
        if self.session and self.session.options.autonomous:
            from nowtime.application.skills.library import History
            from nowtime.application.skills.run import Run, completed
            history = getattr(self.session, "skill_history", None)
            self.session.candidate = (history.record(item, result) if isinstance(history, History)
                                      else routines.verified(item, result))
            if isinstance(getattr(self.session, "skill_run", None), Run):
                completed(self, item, result)
                return
        if self.session and self.session.worklist:
            task = self.session.worklist
            if not task.plan or item.action_id != task.plan.action_id:
                self.hold()
                return
            if result.error:
                if result.submission != "未发出":
                    skill_review.finish(self, "error")
                    self.hold()
                    self.panel.add(result.error, "alert")
                    return
                self.panel.add(result.error, "alert")
            if result.submission != "未发出":
                self.steps.append(item.summary)
            worklist.after_step(self, submitted=result.submission != "未发出",
                                verified=result.submission == "已受理" and result.effect == "已满足")
            return
        if (result.recovery and result.submission == "未发出" and operations.autonomous(self)
                and not item.direct and not self.native.call and (not self.deep or self.deep.channel is not None)
                and self.session.collaboration.miss(item, result.recovery)):
            self.panel.virtual_cursor(None, "")
            self.panel.show_pointer(None)
            self.panel.add("点击目标不明确，正在重新检查用户操作和可用控件。", "hint")
            self.on_message(token, "check_activity", None)
            return
        if result.effect == "部分生效" and not result.error:
            # 目标未完全达成时不自动发起下一次滚动。
            kind, value = "error", result.message
            self.restore_windows()
        elif result.error:
            kind, value = "error", result.error
            self.restore_windows()
        elif result.message:
            kind, value = "file_result", (item, result.message)
        else:
            kind, value = "executed", item.summary
            if result.effect == "已满足":
                outcome = "已核实本步结果。"
            elif result.submission == "已受理":
                outcome = "已提交这一步，正在核对实际结果。"
    if kind == "file_result":
        item, outcome = value
        remember_outcome = True
        self.working = False
        if item.direct and not self.native.call:
            kind, value = "result", outcome
        else:
            kind, value = "executed", item.summary
    if self.native.call:
        if kind in ("executed", "error"):
            self.native.completed(kind, value, outcome=outcome)
        return
    if kind == "chunk":
        self.text += value
        self.reply.setText(self.text)
        if self.activity != "回复中":
            self.activity = "回复中"
            self.refresh()
        return
    if kind == "status":
        self.activity = value
    elif kind == "finish":
        if self.steps:
            self.panel.virtual_cursor(None, "")
        if self.session:
            self.session.complete(value, self.steps)
        else:
            self.history.extend(
                [
                    {"role": "user", "content": self.question},
                    {"role": "assistant", "content": value},
                ]
            )
            self.history = self.history[-16:]
        self.reply = None
        self.busy = False
        self.activity = ""
    elif kind == "proposal":
        if operations.queue(self, value, len(self.steps) + 1):
            schedule(
                operations.pause_before_step(self), lambda: self.auto_step(token, value)
            )
    elif kind == "executed":
        self.working = False
        self.restore_windows()
        self.steps.append(value)
        self.panel.add(outcome or operations.receipt(value), "hint")
        if remember_outcome and self.session:
            self.session.remember("assistant", outcome)
        limit = 12 if self.session else 6
        if len(self.steps) >= limit:
            if self.session:
                self.session.complete("本轮到达步骤上限，请用户核实。")
            self.cancel()
            self.panel.add(f"本轮已执行 {limit} 步，请核对结果。", "hint")
        else:
            if self.session:
                self.session.after = monotonic()
            if self.deep:
                self.text = ""
            self.analyze()
    elif kind == "result":
        skill_review.finish(self, kind)
        active = self.session
        if active:
            active.complete(value, self.steps)
        self.cancel()
        self.panel.add(value)
        if not active:
            self.panel.add("已停止共享。", "hint")
    elif kind == "error":
        skill_review.finish(self, kind)
        if self.session:
            self.session.pause(self.steps, self.working)
        self.cancel()
        self.panel.add(value, "alert")
    self.refresh()
