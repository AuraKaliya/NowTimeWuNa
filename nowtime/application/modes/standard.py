"""Bridge the screen sampler, the foreground conversation and cancellable notices."""

from __future__ import annotations

from time import monotonic

from nowtime.application.ports.registry import resolve as service
from nowtime.application.ports.runtime import mailbox, QTimer

from nowtime.application.conversation import turns
from nowtime.application.actions.worklist import advance
from nowtime.application.actions import daily
from nowtime.application.modes.duplex import DeepRoom
from nowtime.application.session import Session


class LiveLink:

    def __init__(self, owner):
        self.owner = owner
        self.current = None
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
        if options.autonomous:
            from nowtime.application.routines import restore

            s.routines = restore(getattr(c.cfg, "routines", []))
        w.set_live(True)
        c.dock()
        w.scope_title.setText("正在连接…")
        w.scope_text.setText("Esc 停止共享")
        if options.source is None and options.text_reply:
            tip = "麦克风在本机转写，不读取屏幕。可直接说话或打字，按 Esc 结束。"
        elif options.source is None:
            tip = "仅语音模式。麦克风在本机转写，可以直接插话。按 Esc 结束。"
        elif options.operate:
            tip = "已开启连续导航。" if options.auto else "每步操作都会先征求确认。"
            tip += "说“停一下”或直接提出修改。"
            if options.autonomous:
                tip = "已开启自主操作。后台直接执行，每轮最多 12 步。说“停一下”或按 Esc 可停止。"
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
        w.add(tip, "hint")
        if options.alerts:
            w.add("变化提醒已开启" + (" · " + options.topic if options.topic else "。"), "hint")
        try:
            s.start()
            self.owner.panel.end_live.setToolTip("关闭实时观察和麦克风 (Esc)")
        except Exception:
            self.fail("无法开始观察，请重新选择共享范围。")
            return
        self.timer.start()
        if options.deep:
            try:
                c.deep = DeepRoom(c, s)
                c.deep.begin()
            except Exception:
                self.fail("双工语音初始化失败，请检查本地语音组件。")
                return
        elif options.native:
            w.live.setChecked(False)
            w.native.setChecked(True)
            try:
                c.native.begin(s)
            except Exception:
                self.fail("原生音视频初始化失败。")
                return
        elif options.mic:
            w.mic.setChecked(True)
        c.refresh()
        w.entry.setFocus()

    def end(self):
        s = self.current
        if s:
            self.current = None
            self.timer.stop()
            if self.owner.deep:
                room, self.owner.deep = self.owner.deep, None
                room.close()
                self.owner.launch(room.join)
            self.owner.native.end()
            self.owner.panel.native.setChecked(False)
            s.close()
            self.owner.panel.set_live(False)
            self.owner.dock()
            if s.feed:
                self.owner.launch(lambda: s.feed.wait_closed(1.5))

    def fail(self, message):
        self.owner.silence()
        self.owner.panel.add(message + " 已停止共享。", "alert")

    def tick(self):
        s = self.current
        c = self.owner
        if s is None or c.closing:
            return
        now = monotonic()
        frame = s.sample(now) if s.feed else None
        if s.closed.is_set() or (s.stale and not s.source.monitor):
            self.fail("采样中断，未使用旧画面。")
            return
        c.commands.publish()
        if s.stale:
            if c.deep:
                c.deep.tick(now, None)
            c.panel.wait_for_frame()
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
        if s.deferred is not None and s.feed.latest(max_age=1.5):
            token, proposal, automatic = s.deferred
            if token != c.generation or c.pending is not proposal or c.stop.is_set():
                s.deferred = None
            elif not c.near and not c.modal:
                s.deferred = None
                c.execute(automatic=automatic)
        if s.options.native:
            c.native.tick(frame, mode, now)
            return
        if c.deep:
            c.deep.tick(now, frame)
            if not s.feed:
                return
        if s.worklist is not None and not c.pending:
            advance(c, frame, now)
            return
        if c.pending and now - c.pending.snapshot.created > 60:
            c.hold()
            c.panel.add("上一步已超时，请重新说出要求。", "hint")
            return
        if (
            c.busy
            or c.narrating
            or c.near
            or c.modal
            or c.pending
            or (c.deep and (c.deep.floor.waiting or c.deep.preview or c.deep.prefix))
            or (c.deep and c.deep.analysis and c.deep.analysis.active)
            or now < c.not_before
            or c.panel.entry.toPlainText().strip()
        ):
            return
        if getattr(s, "planner", None) is not None:
            # 受限规划会话不允许从主动提醒旁路发送原始画面。
            return
        packet = s.notice(now)
        if not packet:
            return
        cancel, frame, previous = packet
        provider = (
            s.options.provider
            if s.options.text_reply
            else (service("tool_calls").FLASH if c.deep else c.cfg.provider)
        )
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
        if kind == "error":
            self.fail(value)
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
        if text and text != s.last_note and not (c.busy or c.near or c.narrating):
            s.last_note = text
            c.panel.add("观察到  " + text, "hint")
            s.remember("assistant", text)
            if c.cfg.read_aloud:
                if c.deep:
                    c.deep.alert(text)
                else:
                    c.voice.say(turns.speakable(text))
        c.refresh()

    def request(self):
        c = self.owner
        if c.deep:
            c.deep.request()
            return
        s = self.current
        provider = c.cfg.provider
        mode = "act" if s.options.operate else "chat"
        goal, steps, dialogue = c.question, c.steps.copy(), s.dialogue.copy()
        since = s.after
        fence = c.action_fence

        def ask(stop, post):
            packet = s.frame_for_turn(stop, since, fence)
            if packet is not None and not (stop.is_set() or s.closed.is_set()):
                frame, history = packet
                if getattr(s, "planner", None) is not None:
                    if not frame.autonomous or steps:
                        post("error", "当前规划已结束，不能切换到其他模型路径。")
                        return
                    s.planner.plan(s, provider, frame, goal, stop, post)
                    return
                from nowtime.application.conversation import locate
                if (not steps and getattr(frame, "detail", None) and locate.requested(goal)
                        and (not s.options.operate or getattr(s.options, "visual_explore", False))):
                    post("status", "正在定位预览中的候选…")
                    message, position = locate.mark(provider, frame, goal, stop, lambda: s.feed.latest(max_age=1.5))
                    if not stop.is_set() and not s.closed.is_set():
                        post("read_marker", (message, position, frame))
                    return
                if frame.autonomous and steps and getattr(s.options, "visual_explore", False):
                    from nowtime.application.actions.evidence import model_answer
                    post("result", model_answer("", frame, steps, goal))
                    return
                if frame.autonomous and not steps:
                    from nowtime.application.actions.evidence import model_answer
                    from nowtime.application.actions import visual_goal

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
                    if visual and visual_goal.read_only(goal):
                        explain()
                        return
                    bound = visual and (visual_goal.parse(goal) or visual_goal.clearing(goal))
                    plan = None if bound else s.resolve_local(frame, goal)
                    if plan:
                        post("proposal", plan)
                        return
                    if visual and not bound:
                        # 视觉模式不得把未绑定的自然语言转给可自由提议点击的旧路径。
                        if any(word in goal for word in ("图层", "把它", "上一", "选中", "隐藏", "连接到", "点击")):
                            post("error", "请明确指定要操作的工具、图层名称或两个端口。没有发送输入。")
                        else:
                            explain()
                        return
                    if daily.run(s, provider, frame, goal, stop, post, fence):
                        return
                    if visual:
                        explain()
                        return
                post("status", "正在看…" if mode == "chat" else "正在分析窗口…")
                turns.live(provider, frame, history, goal, dialogue, steps, mode, stop, post)

        c.work(ask)
