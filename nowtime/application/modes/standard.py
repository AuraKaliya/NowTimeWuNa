"""Bridge the screen sampler, the foreground conversation and cancellable notices."""

from __future__ import annotations

from time import monotonic

from nowtime.application.ports.runtime import mailbox, QTimer

from nowtime.application.conversation import awareness, turns
from nowtime.application.conversation.listening import ListeningPreview
from nowtime.application.actions.worklist import advance
from nowtime.application.actions import daily
from nowtime.application.modes.duplex import DeepRoom
from nowtime.application.session import Session


class LiveLink:

    def __init__(self, owner):
        self.owner = owner
        self.current = None
        self.listening_preview = None
        self.update_ready = mailbox(self.deliver)
        self.timer = QTimer(self)
        self.timer.setInterval(160)
        self.timer.timeout.connect(self.tick)

    def begin(self, options):
        c = self.owner
        c.silence()
        c.panel.reset()
        c.history.clear()
        w = c.panel
        s = self.current = Session(options, self.update_ready.emit)
        self.listening_preview = ListeningPreview(s)
        if options.foreground_control:
            try:
                c.control_monitor.open()
            except OSError:
                self.fail("未能启用键鼠接管检测，请重新开启控制。")
                return
        if options.autonomous:
            from nowtime.application.routines import restore

            s.routines = restore(getattr(c.cfg, "routines", []))
        w.set_live(True)
        c.dock()
        w.scope_title.setText("正在连接…")
        w.scope_text.setText("双按 Esc 停止共享")
        if options.once:
            c.label_target()
            w.scope.hide()
            w.reject.setToolTip("拒绝并结束任务")
            tip = f"{options.mode}。等待时不读屏。说完或发送后会读取所选范围，同一目标自动接续。任务结束后停止共享。"
        elif options.source is None:
            tip = "语音在本机识别，不读取屏幕。可直接说话或打字，双按 Esc 结束。"
        elif options.operate:
            tip = "已开启连续导航。" if options.auto else "每步操作都会先征求确认。"
            tip += "说“停一下”或直接提出修改。"
            if options.autonomous:
                tip = "已开启自主操作。每轮最多 12 步，双按 Esc 结束共享。"
        else:
            tip = "正在持续观察，可随时提问。当前只读，不会操作鼠标或键盘。"
        if options.progressive:
            tip = "已开启自主操作。可以让我逐步查找、整理和记录，每轮探索最多 16 步。说“停一下”可暂停。"
        if getattr(options, "visual_explore", False):
            active = "、".join(name for k, name in (("click", "点击"), ("scroll", "滚动"), ("drag", "拖动"))
                              if k in options.visual_gestures)
            tip = "视觉探索已开启。试试“找一下裁切工具”。" + (
                f"自绘区域允许后台{active}，最多六步导航。" if active else "自绘区域只定位。")
            tip += "随时可说“停一下”。"
            if options.visual_memory:
                tip += "已开启经验积累，可说“清除当前软件的探索经验”。"
        if options.foreground_control:
            tip += " 前台优先使用虚拟键鼠，必要时使用系统键鼠。接管后说“继续”可恢复。"
        w.add(tip, "hint")
        if options.alerts:
            w.add("变化提醒已开启" + (" · " + options.topic if options.topic else "。"), "hint")
        try:
            s.start(notify_frames=True)
            self.owner.panel.end_live.setToolTip("关闭实时观察和麦克风 (双按 Esc)")
        except Exception:
            self.fail("无法开始观察，请重新选择共享范围。")
            return
        self.timer.start()
        if options.duplex:
            try:
                c.deep = DeepRoom(c, s)
                c.deep.begin()
            except Exception:
                self.fail("协作初始化失败，请检查所选服务和输入组件。")
                return
        elif options.native:
            try:
                c.native.begin(s)
            except Exception:
                self.fail("原生音视频初始化失败。")
                return
        elif options.mic:
            w.mic.setChecked(True)
        c.refresh()
        w.entry.setFocus()

    def preview(self, words=""):
        """共享一个可撤销的预定位入口，空文本终止当前预览。"""
        if self.listening_preview:
            self.listening_preview.revise(self.owner, words)

    def end(self):
        s = self.current
        if s:
            from nowtime.application.skills import review
            review.finish(self.owner, "cancel", session=s)
            self.preview()
            self.listening_preview = None
            self.current = None
            if s.options.foreground_control:
                self.owner.control_monitor.close()
            self.timer.stop()
            if self.owner.deep:
                room, self.owner.deep = self.owner.deep, None
                room.close()
                self.owner.launch(room.join)
            self.owner.native.end()
            s.close()
            self.owner.panel.set_live(False)
            self.owner.dock()
            feed = s.observer
            if feed:
                self.owner.launch(lambda: feed.wait_closed(1.5))

    def fail(self, message):
        self.owner.silence()
        self.owner.panel.add(message + " 已停止共享。", "alert")

    def tick(self):
        s = self.current
        c = self.owner
        if s is None or c.closing:
            return
        now = monotonic()
        previous = s.continuity
        frame = s.sample(now) if s.feed else None
        if s.closed.is_set():
            self.fail("采样中断，未使用旧画面。")
            return
        if s.stale or previous != s.continuity:
            if self.listening_preview:
                self.listening_preview.clear(c.panel)
            c.panel.virtual_cursor(None, "")
            if s.lesson is not None:
                s.lesson = None
                c.supersede_voice()
                c.panel.add("示范观察中断，已丢弃本次示范。共享仍在继续。", "hint")
                c.refresh()
        c.commands.publish()
        if c.pending and not s.options.native and now - c.pending.snapshot.created > 60:
            s.deferred = None
            if s.goal:
                c.disarm()
            else:
                c.hold()
            c.panel.add("上一步已超时，请重新说出要求。", "hint")
            return
        if self.listening_preview:
            self.listening_preview.tick(c, now)
        if s.stale:
            if c.deep:
                c.deep.tick(now, None)
            if s.options.native:
                c.native.tick(None, s.options.mode, now)
            c.panel.wait_for_frame(s.wait_reason)
            return
        mode = s.options.mode
        if frame and getattr(s, "visual_mark", None) is not None:
            from nowtime.application.conversation.locate import matches
            if not matches(s.visual_mark, frame):
                s.visual_mark = None
                c.panel.virtual_cursor(None, "")
        if frame and not s.options.native:
            if not s.source.vision:
                mode += " · 文字"
            c.panel.show_frame(frame, mode, s.sent, s.alerts,
                               collaboration=s.collaboration if s.options.autonomous else None)
        if s.lesson is not None:
            from nowtime.application.skills.teaching import tick as teaching_tick
            teaching_tick(c, frame)
            return
        if s.options.native:
            # 原生请求有独立的票据与截止时间，过期检查优先于唤醒待执行项。
            c.native.tick(frame, mode, now)
        if s.deferred is not None and s.feed.latest(max_age=1.5):
            token, proposal, automatic = s.deferred
            if token != c.generation or c.pending is not proposal or c.stop.is_set():
                s.deferred = None
            elif not c.near and not c.modal:
                s.deferred = None
                c.execute(automatic=automatic)
        if s.options.native:
            return
        if c.deep:
            c.deep.tick(now, frame)
            if not s.feed:
                return
        if s.skill_run and not c.pending:
            from nowtime.application.skills.run import advance as advance_skill
            advance_skill(c, now)
            return
        if s.worklist is not None and not c.pending:
            advance(c, frame, now)
            return
        if (
            c.busy
            or c.near
            or c.modal
            or c.pending
            or (c.deep and (c.deep.preview or c.deep.draft.prefix))
            or (c.deep and c.deep.analysis and c.deep.analysis.active)
            or now < c.not_before
            or c.panel.entry.toPlainText().strip()
        ):
            return
        packet = s.notice(now)
        if not packet:
            return
        cancel, frame, previous = packet
        provider = None if s.options.local_only else s.options.provider or c.cfg.provider
        if provider is None:
            s.stop_notice()
            return
        # Do not provide full chat history or send prior tool results on passive requests.
        notes = [{"role": "assistant", "content": s.last_note}] if s.last_note else []
        c.refresh()

        def analyze():
            def post(kind, value):
                if not cancel.is_set() and not s.closed.is_set():
                    self.update_ready.emit(s, "alert", (cancel, value))

            try:
                turns.live(provider, frame, previous, s.options.topic, notes, [], "alert", cancel, post)
            except Exception:
                if not cancel.is_set() and not s.closed.is_set():
                    self.update_ready.emit(s, "alert_error", cancel)

        c.launch(analyze)

    def deliver(self, s, kind, value):
        c = self.owner
        if s is not self.current or c.closing:
            return
        if kind == "task_feed_error":
            feed, reason = value
            if feed is s.feed:
                self.fail(reason)
            return
        if kind == "sample":
            s.consume_signal()
            self.tick()
            return
        if kind == "error":
            self.fail(value)
            return
        if s.in_flight:
            latest = s.feed.latest(max_age=2.0)
            if not latest or latest.continuity != s.in_flight.continuity:
                s.stop_notice()
                return
        if kind == "alert_error":
            if s.notice_stop is value:
                s.stop_notice()
                s.alerts = False
                c.panel.add("变化分析失败，已暂停自动提醒。仍可主动提问。", "alert")
                c.refresh()
            return
        token, text = value
        if s.notice_stop is not token or token.is_set():
            return
        s.acknowledge(token)
        if text and text != s.last_note and not (c.busy or c.near):
            s.last_note = text
            c.panel.add("观察到  " + text, "hint")
            s.remember("assistant", text)
        c.refresh()

    def followup(self):
        """正常补充直接进入一次现场决策。明确暂停和旧采集未退出时单独处理。"""
        c, session = self.owner, self.current
        retired = session.observer
        if session.goal.paused:
            permission = "只读" if session.turn_read_only else session.options.mode
            task = awareness.TaskContext(permission, session.goal.question)
            messages = awareness.paused_messages(c.question, session.dialogue, task)
            provider = session.options.provider or c.cfg.provider

            def check(stop, post):
                """暂停时仅判断是否恢复，不接收任何画面或动作。"""
                if stop.is_set() or session.closed.is_set():
                    return
                result = turns.paused_input(provider, messages, stop)
                if result and result.kind == "resume" and retired and not retired.wait_closed(1.5):
                    raise ValueError("上一轮观察尚未退出，已停止本次共享。")
                if result and not stop.is_set() and not session.closed.is_set():
                    post("followup", result)

            c.work(check)
        elif session.observer_ready:
            session.prepare_observation(c.question)
            c.analyze()
        else:
            def wait(stop, post):
                """让界面继续接收改口，等旧观察实际退出后再在主线程启动新观察。"""
                if stop.is_set() or session.closed.is_set():
                    return
                if not retired.wait_closed(1.5):
                    raise ValueError("上一轮观察尚未退出，已停止本次共享。")
                if not stop.is_set() and not session.closed.is_set():
                    post("observer_ready", retired)

            c.work(wait)

    def request(self):
        c = self.owner
        if c.deep:
            c.deep.request()
            return
        s = self.current
        provider = s.options.provider or c.cfg.provider
        mode = "chat" if s.turn_read_only else "act"
        task = None
        if s.goal:
            task = awareness.TaskContext("只读" if mode == "chat" else s.options.mode,
                                         s.goal.question if s.goal.deciding else None)
        goal, steps, dialogue = c.question, c.steps.copy(), s.dialogue.copy()
        since = s.after
        fence = c.action_fence

        def ask(stop, post):
            packet = s.frame_for_turn(stop, since, fence)
            if packet is not None and not (stop.is_set() or s.closed.is_set()):
                frame, history = packet
                from nowtime.application.conversation import locate
                if not s.options.once and not steps and getattr(frame, "detail", None) and not s.options.operate and locate.requested(goal):
                    post("status", "正在定位预览中的候选…")
                    message, position = locate.mark(provider, frame, goal, stop, lambda: s.feed.latest(max_age=1.5))
                    if not stop.is_set() and not s.closed.is_set():
                        post("read_marker", (message, position, frame))
                    return
                if frame.autonomous and steps and getattr(s.options, "visual_explore", False):
                    from nowtime.application.actions.evidence import model_answer
                    post("result", model_answer("", frame, steps, goal))
                    return
                # 本机起步只看当前一句。追加对象或改口必须连同原目标和限制一起规划。
                if frame.autonomous and not steps and not (s.options.once and len(dialogue) > 1):
                    from nowtime.application.actions.evidence import model_answer

                    def explain():
                        """仅以普通图文协议回答，任何模型输出都不会作为工具提议。"""
                        if not frame.image or not provider.vision:
                            post("error", "当前没有可供分析的授权画面。")
                            return
                        # 操作面板没有流式回复气泡，完整回答经只读口径核对后一次显示。
                        def answer(kind, text):
                            if kind == "finish" and not stop.is_set():
                                if text.lstrip().startswith(("{", "[{", "```json")):
                                    post("error", "没有收到可用的视觉说明，未执行操作。")
                                else:
                                    post("result", model_answer(text, frame, (), goal))

                        turns.live(provider, frame, history, goal, dialogue, (), "chat", stop, answer)
                        return
                    visual = getattr(s.options, "visual_explore", False)
                    if visual:
                        # 开放式语义入口不允许失败后回退到旧的任意动作提议。
                        if not daily.run(s, provider, frame, goal, stop, post, fence, explain=explain):
                            explain()
                        return
                    if daily.first_step(s, provider, frame, goal, stop, post, fence):
                        return
                post("status", "正在看…" if mode == "chat" else "正在分析窗口…")
                turns.live(provider, frame, history, goal, dialogue, steps, mode, stop, post,
                           task=task)

        c.work(ask)
