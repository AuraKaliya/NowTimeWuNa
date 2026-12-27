"""持续输入与只读预览的共享状态。定稿后由各会话模式独立调度。"""

from threading import Lock
from time import monotonic

from nowtime.application import session as realtime
from nowtime.application.conversation import local_intent


class SpeechDraft:
    """普通协作和本机转写共用的停顿衔接。只在界面线程更新，不能授权操作。"""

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
        """续说后的一次短补字仍可能来自前一句，暂不放行。"""
        words = self._combined(value)
        revised = words != self.partial
        tail = words.removeprefix(self.before_pause)
        if revised and not (self.resumed and len(tail) <= 4 and tail != words):
            self.resumed = False
        self.partial = words
        return words, revised

    def finish(self, value):
        """返回 None 表示仍在等续句，前半句不能作为正式指令。"""
        words = self._combined(value)
        if self.resumed and words and realtime.command(words) == "direct":
            self.prefix, self.partial = words[-2000:], ""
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

    def supersede(self, *, reset=False):
        with self.lock:
            self.epoch += 1
            self.draft.reset()
            if reset:
                self.active = None

    def stamp(self, kind):
        """调用方持锁到停止信号已置位，避免旧事件误停新任务。"""
        if kind == "onset":
            self.sequence += 1
        if kind == "onset" or (kind == "partial" and self.active is None):
            self.active = self.epoch
        stamp = self.epoch if self.active is None else self.active
        if kind == "final":
            self.active = None
        return stamp


class ListeningPreview:
    """增量转写只用于本地查找。标记只绑定正在展示的共享帧，不持有执行接口。"""

    def __init__(self, session):
        """每次共享独立保存暂定文字，不写入对话和任务历史。"""
        self.session = session
        self.words = ""
        self.deadline = self.requested = 0.0
        self.mark = None

    def clear(self, panel):
        """撤回本轮标记，保留执行器随后接管的指针。"""
        if self.mark is not None:
            panel.virtual_cursor(None, "")
        self.mark = None
        self.words = ""

    def revise(self, owner, words):
        """改口立即撤下旧标记。缺帧时主动请求新观察，限制刷新频率。"""
        self.clear(owner.panel)
        s = self.session
        if not words or not s.feed or s.closed.is_set() or owner.session is not s:
            return
        if s.visual_mark:
            s.visual_mark = None
            owner.panel.virtual_cursor(None, "")
        now = monotonic()
        self.words = str(words).strip()[-2000:]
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
        hit = None
        if (frame and not s.stale and frame.version == s.latest_version and fence.released.is_set()
                and frame.created > after and (frame.snapshot is None or s.observes(frame.snapshot))):
            hit = local_intent.mentioned(self.words, frame, after)
            if (not hit and owner.deep and owner.deep.local.reader and frame.image
                    and (not frame.snapshot or frame.snapshot.created > after)):
                # OCR 只可提供临时位置，不将识别内容加入模型历史。
                hit = owner.deep.local.resolve(self.words, frame, final=False)
        mark = (hit.position if frame.image else None, "预览 · " + hit.text) if hit and hit.position else None
        if mark != self.mark:
            self.mark = mark
            panel.virtual_cursor(*(mark or (None, "")))
