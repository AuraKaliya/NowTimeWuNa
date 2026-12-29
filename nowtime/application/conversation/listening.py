"""持续输入与只读预览的共享状态。定稿后由各会话模式独立调度。"""

from threading import Lock
from weakref import ref
from time import monotonic

from nowtime.application import session as realtime
from nowtime.application.conversation import local_intent
from nowtime.application.ports.audio import FinalText


class SpeechDraft:
    """本机语音输入的停顿衔接。只在界面线程更新，不能授权操作。"""

    def __init__(self):
        """衔接次数只用于当前会话的诊断。"""
        self.joins = 0
        self.reset()

    def reset(self):
        """键盘接管、结束共享或定稿时清除整条临时转写。"""
        self.prefix = self.partial = self.before_pause = ""
        self.quiet = self.resumed = False

    def onset(self):
        """新声音可能比上一句定稿更早到达。"""
        self.resumed = bool(self.quiet and self.partial)
        self.before_pause = self.partial if self.resumed else ""
        self.quiet = False

    def _combined(self, value):
        """停止和结束共享单独处理，不能被保留的前半句覆盖。"""
        text = str(value).strip()
        if not self.prefix or not text or realtime.command(text) != "direct":
            return text
        return (self.prefix + " " + text).strip()

    def revise(self, value):
        """停顿后先保留迟到的补字。连续增量可用于预检，实际提交要再核对定稿。"""
        words = self._combined(value)
        revised = words != self.partial
        if self.resumed and revised:
            # 无词元时间的输入须看到续段继续推进，不能只按字数区分旧尾音和新内容。
            if self.partial != self.before_pause and words.startswith(self.partial):
                self.resumed = False
        self.partial = words
        return words, revised

    def finish(self, value):
        """返回 None 表示仍在等续句，前半句不能作为正式指令。"""
        words = self._combined(value)
        pending = self.resumed
        if self.before_pause and isinstance(value, FinalText):
            # 有音频时序就按最后一次起声核对。迟到的修订即使很长也不能唤醒旧指令。
            pending = not value.covers_onset
        if pending and words and realtime.command(words) == "direct":
            self.prefix, self.partial, self.before_pause = words[-2000:], "", ""
            self.resumed = False
            self.joins += 1
            return None
        self.reset()
        return words


class VoiceTurns:
    """按手动接管代次和起声序号淘汰迟到事件，普通改口仍保留本句话的定稿。"""

    KINDS = ("onset", "quiet", "partial", "final")

    def __init__(self):
        self.lock = Lock()
        self.epoch = self.sequence = 0
        self.draft = SpeechDraft()
        self.active = None
        self._last_final = None
        self._final_at = 0.0

    def supersede(self, *, reset=False):
        with self.lock:
            self.epoch += 1
            self.draft.reset()
            self._last_final = None
            if reset:
                self.active = None

    def stamp(self, kind, value=None):
        """调用方持锁到停止信号已置位，避免旧事件误停新任务。"""
        # 识别器可能重投刚交付的定稿。必须在调用方置停止信号之前过滤。
        # 起声或新的增量均能界定下一句，允许用户原话重说和弱声补停。
        if kind in ("onset", "partial"):
            self._last_final = None
        if kind == "onset":
            self.sequence += 1
        if kind == "onset" or (kind == "partial" and self.active is None):
            self.active = self.epoch
        stamp = self.epoch if self.active is None else self.active
        if kind == "final":
            # 弱声可能只有定稿，不能让同样的文字一直失效。只过滤紧邻的重复投递。
            now = monotonic()
            if (value and self._last_final == value and self.active is None
                    and now - self._final_at < 0.25 and realtime.command(value) == "direct"):
                return None
            self.active = None
            if stamp == self.epoch:
                self._last_final = value
                self._final_at = now
        return stamp


class ListeningPreview:
    """增量转写只用于本地查找。标记只绑定正在展示的共享帧，不持有执行接口。"""

    def __init__(self, session):
        """每次共享独立保存暂定文字，不写入对话和任务历史。"""
        self.session = session
        self.words = ""
        self.deadline = self.requested = 0.0
        self.mark = None
        self._checked = None
        self.summary = ""

    def clear(self, panel):
        """撤回本轮标记，保留执行器随后接管的指针。"""
        if self.summary:
            self.summary = ""
            panel.preview_text("")
        if self.mark is not None:
            panel.virtual_cursor(None, "")
        self.mark = self._checked = None
        self.words = ""

    def revise(self, owner, words):
        """改口立即撤下旧标记。缺帧时主动请求新观察，限制刷新频率。"""
        s = self.session
        text = str(words).strip()[-2000:] if words else ""
        if not text or not s.feed or s.closed.is_set() or owner.session is not s:
            self.clear(owner.panel)
            return
        if s.visual_mark:
            s.visual_mark = None
            owner.panel.virtual_cursor(None, "")
        now = monotonic()
        self.words = text
        self.deadline = now + 3.0
        if now - self.requested >= 0.35:
            self.requested = now
            s.feed.refresh()
        self.tick(owner, now)

    def tick(self, owner, now):
        """每次画面更新重新读状态。旧动作未退出、换源或断流时不沿用候选。"""
        if not self.words:
            return
        s = self.session
        panel = owner.panel
        if (now >= self.deadline or s.closed.is_set() or owner.session is not s
                or owner.busy or owner.pending or owner.working or owner.modal):
            self.clear(panel)
            return
        fence = owner.action_fence
        after = max(s.after, fence.finished_at)
        frame = s.feed.latest(max_age=1.0)
        hit, summary = None, ""
        checked = None
        if (frame and not s.stale and frame.version == s.latest_version and fence.released.is_set()
                and frame.created > after and (frame.snapshot is None or s.observes(frame.snapshot))):
            # 同帧的新词要立即查，重复心跳无需重新定位。异步识字仍可在原帧上补回结果。
            if not (owner.deep and owner.deep.local.reader):
                if (self._checked and self._checked[0]() is frame
                        and self._checked[1:] == (self.words, after)):
                    return
                checked = (ref(frame), self.words, after)
            if s.options.autonomous and frame.snapshot:
                from nowtime.application.conversation.early import observation
                summary = observation(s, frame, self.words, after, cfg=getattr(owner, "cfg", None)) or ""
            hit = local_intent.mentioned(self.words, frame, after)
            if (not hit and owner.deep and owner.deep.local.reader and frame.image
                    and (not frame.snapshot or frame.snapshot.created > after)):
                # OCR 只可提供临时位置，不将识别内容加入模型历史。
                hit = owner.deep.local.resolve(self.words, frame, final=False)
        self._checked = checked
        if self.summary != summary:
            self.summary = summary
            panel.preview_text(summary)
        mark = (hit.position if frame.image else None, "预览 · " + hit.text) if hit and hit.position else None
        if mark != self.mark:
            self.mark = mark
            panel.virtual_cursor(*(mark or (None, "")))
