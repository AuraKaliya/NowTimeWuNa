"""会话轮次的开始、中止、动作回执和结束，只通过宿主提供的能力更新视图。"""

import threading
from time import monotonic

from nowtime.application.actions import dispatch as operations
from nowtime.application.actions import handover, worklist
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
    if text in ("保存检查点", "打开检查点"):
        self.open_checkpoints(save=text == "保存检查点")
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
    if text not in ("查看任务进度", "查看软件能力", "查看常用流程", "记住这次流程", "专业技能库"):
        return
    if text == "专业技能库":
        self.open_skills()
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
    limited = self.session and getattr(self.session.options, "once", False) is True
    intent = realtime.command(text, task=limited)
    if handover.paused(self) and intent != "end":
        text = handover.resume(self, text)
        if not text:
            return
    if self.session and getattr(self.session, "lesson", None) is not None:
        from nowtime.application.skills.teaching import Lesson, command
        if isinstance(self.session.lesson, Lesson) and intent != "end":
            if intent == "hold":
                command(self, "放弃示范")
            else:
                self.panel.add("示范中，未提交指令。请先在任务菜单结束或放弃示范。", "hint")
            return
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
        if limited and self.session.goal.waiting:
            self.session.suspend()
            self.refresh()
            self.panel.add("已暂停。可以补充要求，明确说可以继续后再操作。", "hint")
        else:
            self.panel.add("已暂停，可以继续说。", "hint")
    elif limited:
        # 起声可能已经暂停了执行，弱声定稿或文字提交仍需拦住任何在途判断。
        if self.session.goal.active or self.busy:
            self.hold()
        if text.strip().startswith(("新任务：", "新任务:")) and self.session.goal.waiting:
            self.disarm()
            self.panel.add("新目标请在实时协作中重新选择范围。", "hint")
        else:
            self.start(text)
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
    if self.session:
        uncertain = self.working or handover.paused(self) and self.session.input_pending
        self.session.pause(self.steps, uncertain, self.pending, self.text)
        self.session.after = monotonic()
    elif self.busy and self.question:
        if self.reply:
            self.history += [
                {"role": "user", "content": self.question},
                {"role": "assistant", "content": self.text[:800] + "（被打断，按新指令继续）"},
            ]
            self.history = self.history[-16:]
    self.cancel()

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
    self.pending = None
    if (self.session and getattr(self.session.options, "once", False) is True
            and self.session.goal.observing):
        # 暂停、澄清已在撤销前转入等待。其它退出必须同时释放范围和语音。
        self.link.end()
        self.panel.mic.setChecked(False)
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
    self.cancel()
    self.stop = threading.Event()
    self.busy = True
    self.question = text
    self.panel.add(text, "user")
    self.text = ""
    if self.session:
        try:
            if self.session.options.once and self.session.goal.waiting:
                self.session.followup(text)
                self.activity = "已暂停 · 正在理解补充" if self.session.goal.paused else "正在核对补充…"
                self.refresh()
                self.link.followup()
                return
            self.session.begin(text)
        except (DesktopError, OSError, RuntimeError, ValueError) as exc:
            self.disarm()
            self.panel.add(str(exc) if isinstance(exc, DesktopError) else "无法开始本次观察。", "alert")
            return
        if not self.session.options.operate and not self.deep and not self.session.options.once:
            self.reply = self.panel.add("…")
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
    self.link.request()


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


def _followup(self, reply):
    """只在主线程应用最新定稿的归属。任何分支都不能代替操作批准。"""
    session = self.session
    if (not session or not session.goal or not (session.goal.deciding or session.goal.paused) or not self.busy
            or not isinstance(reply, turns.Followup)):
        return
    goal = session.goal
    if reply.kind in {"new", "end"}:
        self.disarm()
        if reply.kind == "new":
            self.panel.add("这是另一个目标，请在实时协作中重新选择范围。", "hint")
        return
    try:
        note = session.apply_followup(self.question, reply)
    except (DesktopError, OSError, RuntimeError, ValueError) as exc:
        self.disarm()
        self.panel.add(str(exc) if isinstance(exc, DesktopError) else "无法恢复本次观察。", "alert")
        return
    if goal.active:
        if reply.outcome:
            self.on_message(self.generation, *reply.outcome)
        else:
            # 明确暂停后的恢复只核对了文字，须重新观察。
            self.analyze()
        return
    self.cancel()
    if note:
        session.remember("assistant", note)
        self.panel.add(note)


def _review_appearance(owner, frame, status):
    """只用原授权的新画面。评审失败仍报告已核实的操作，不恢复清单。"""
    from nowtime.core.profiles import ProviderError

    session = owner.session
    provider = session.options.provider or owner.cfg.provider
    question = owner.question
    feed = session.feed

    def review(stop, post):
        """回包时核对原授权、对象修订及停止信号，迟到结果不能覆盖新任务。"""
        try:
            result = turns.review_appearance(provider, question, (frame.image,), stop)
        except (ProviderError, ValueError):
            result = None
        if stop.is_set() or session.closed.is_set():
            return
        fresh = feed.latest(max_age=1.5)
        if (not fresh or not fresh.snapshot or not session.owns(fresh.snapshot)
                or fresh.snapshot.capabilities != frame.snapshot.capabilities):
            post("result", "已执行，现场有变化，请重新核对外观和当前对象。")
            return
        if not result:
            post("result", status + "未取得可用的外观判断。")
            return
        verdict = {"consistent": "可见外观吻合", "mismatch": "外观有偏差", "unclear": "外观待确认"}
        post("result", status + verdict[result["verdict"]] + "。" + result["evidence"])

    owner.activity = "核对外观…"
    owner.work(review)


def on_message(self, token, kind, value):
    """按代次核对工作结果并决定是否继续。"""
    if self.closing or token != self.generation or self.stop.is_set():
        return
    if handover.paused(self) and kind in ("proposal", "check_activity", "followup"):
        return
    if kind == "observer_ready":
        session = self.session
        if (session and session.goal and session.goal.deciding and self.busy
                and value is session.observer):
            try:
                session.prepare_observation(self.question)
                self.analyze()
            except (DesktopError, OSError, RuntimeError, ValueError) as exc:
                self.disarm()
                self.panel.add(str(exc) if isinstance(exc, DesktopError) else "无法开始本次观察。", "alert")
        return
    if kind == "followup":
        _followup(self, value)
        return
    if (kind != "error" and self.session and getattr(self.session.options, "once", False) is True
            and not self.session.goal.active):
        # 未接纳为同目标时禁止直接交付窗口提议、回执或完成声明。
        return
    outcome = None
    remember_outcome = False
    if kind == "clarify":
        active = self.session
        if (not active or getattr(active.options, "once", False) is not True
                or not active.goal.active or self.pending or self.working):
            return
        active.clarify(value, self.steps)
        self.cancel()
        self.panel.add(value)
        return
    if kind == "proposal" and isinstance(value, worklist.Worklist):
        if not operations.autonomous(self) or self.native.call or self.session.worklist:
            return
        self.session.worklist = value
        worklist.advance(self, self.session.feed.latest(max_age=1.5), monotonic())
        return
    if kind == "review_appearance":
        _review_appearance(self, *value)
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
    if kind == "control_focus":
        value.activate(self)
        return
    if kind == "planning_takeover":
        if self.session is value:
            handover.take_over(self)
        return
    if kind == "control_yielded":
        if self.working and value[1] is self.action_fence.last:
            handover.take_over(self)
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
        if kind == "status" and self.working:
            self.activity = value
            self.refresh()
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
        step = len(self.steps) + 1
        if self.session and getattr(self.session.options, "once", False) is True:
            if not self.session.goal.active or self.session.goal.read_only:
                return
            step = self.session.goal.attempts + 1
        if operations.queue(self, value, step):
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
        single = self.session and getattr(self.session.options, "once", False) is True
        limit = 6 if single and not self.session.options.autonomous else 12
        if (self.session.goal.attempts if single else len(self.steps)) >= limit:
            if self.session:
                self.session.complete("本轮到达步骤上限，请用户核实。")
            self.cancel()
            self.panel.add(f"已到 {limit} 步操作上限，请核对实际结果。", "hint")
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
        if active and getattr(active.options, "once", False) is True:
            self.panel.add("已停止共享。", "hint")
    elif kind == "error":
        skill_review.finish(self, kind)
        if self.session:
            self.session.pause(self.steps, self.working)
        if self.session and getattr(self.session.options, "once", False) is True:
            self.disarm()
        else:
            self.cancel()
        self.panel.add(value, "alert")
    self.refresh()
