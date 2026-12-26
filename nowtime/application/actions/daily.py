"""日常协作中的逐步规划。使用正式指令、固定窗口组和当前服务，一轮一份授权。"""

from contextlib import contextmanager
from time import monotonic
import re

from nowtime.application.actions.daily_values import (
    NEVER as _NEVER, PRIVATE as _PRIVATE, QUOTE as _QUOTE, attachment, count_lines, document_done,
    document_values, ready, verify_answer, verify_text, verify_window, web_fields_ready,
)
from nowtime.application.actions.evidence import advice_only
from nowtime.application.actions import visual_goal
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.actions.workflow import Workflow
from nowtime.application.ports.actions import ActionResult
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import DesktopError, Takeover
from nowtime.core.profiles import LOCAL_VISION


_INTENT = re.compile(r"逐步|逐层|探索|查找|查询|检索|找到|搜索|查看|浏览|筛选|查.{0,18}(?:编号|分类|项目|附件|清单|报告|工单|版本)|"
                     r"写字板|分行|[两二三四五六七八九十\d]行|逐行|接着|然后|随后|再把|再将|先.{1,40}再|依次|各复制|"
                     r"记录到|整理|展开|进入|切换到|批量|复制到.+[，。；].*(?:移动|复制)到")
_EXCLUDE = re.compile(r"演示|拖动|拖放|拖拽|按键|快捷键|朗读|后台分析|识别窗口文字|(?:打开|启动).{0,6}(?:程序|应用|软件)")


def requested(options, provider, words):
    """仅定稿发起。讲解、已有专用手势、仅本机和原生音视频沿用原入口。"""
    if (not getattr(options, "progressive", False) or provider in (None, LOCAL_VISION)
            or not options.autonomous or not options.operate or options.native
            or not options.source or not options.source.hwnd or options.source.follow):
        return False
    if getattr(options, "visual_explore", False):
        return visual_goal.clearing(words) or visual_goal.parse(words) is not None
    intent = _QUOTE.sub("", words)
    if advice_only(words) or (_EXCLUDE.search(intent) and not (getattr(options, "canvas", False) and "画布" in intent)):
        return False
    if getattr(options, "canvas", False) and "画布" in intent:
        return True
    # 显示偏好等原有短指令仍可交给当前单步工具，不改为陌生网页导航。
    if re.match(r"^(?:请|帮我|先)*(?:勾选|取消勾选|选中)", intent) and not re.search("查|探索|浏览", intent):
        return False
    return bool(_INTENT.search(intent))


class Grant:
    """固定原话、共享范围、代次和输入归属。工作线程只能提交本轮在场的端口。"""

    def __init__(self, session, frame, words, stop):
        """只保留本轮的对象，关闭或改口使所有旧菜单立即失效。"""
        self.session, self.frame, self.words, self.stop = session, frame, words, stop
        self.options = session.options
        self.targets = tuple((w.hwnd, w.pid) for w in getattr(frame.snapshot, "clients", (frame.snapshot,)))
        self.ctx = None
        self.ports = {}
        self.stats = []
        self.reserve_review = None
        self.deadline = None

    def is_set(self):
        """与普通执行器共用取消信号。"""
        s = self.session
        return (self.stop.is_set() or self.deadline is not None and monotonic() >= self.deadline
                or s.closed.is_set() or s.interrupted or s.last_user != self.words
                or self.options is not s.options or s.source != self.options.source)

    def wait(self, timeout):
        """阻塞期间也响应中断。"""
        return self.stop.wait(timeout) or self.is_set()

    def check_words(self, words):
        """只允许原始定稿。"""
        if self.is_set() or self.words != words or not self.options.progressive:
            raise DesktopError("任务已更改，旧计划停止。")

    def check(self, frame):
        """提交和模型请求前同时检查曾经接管又离开的情况。"""
        self.check_words(self.words)
        s = self.session
        latest = s.feed.latest(max_age=1.5)
        if (frame is not self.frame or not frame.autonomous or not s.owns(frame.snapshot)
                or not latest or not latest.snapshot or not s.owns(latest.snapshot)):
            raise DesktopError("共享窗口或画面已变化，已停止旧计划。")
        active = latest.snapshot.activity
        blocked = [t for t in self.targets if not active or active.blocks(t[0], frame.created)]
        if blocked:
            raise Takeover("检测到用户操作或输入归属不明，已让出窗口。", windows=blocked)
        s.collaboration.guard_windows(self.targets, self.ctx.action_id if self.ctx else None)

    def planning_choices(self, states, choices, trace):
        """未取得原话要求的全部来源前，不向模型提供尚未授权的目标写入。"""
        if web_fields_ready(self.words, states, trace):
            return [c for c in choices if c.app != "网页"]
        if "网页" in states and {"写字板", "文件"} & states.keys():
            try:
                self._ready(states, trace)
            except ValueError:
                return [c for c in choices if c.app not in ("写字板", "文件")]
        return choices

    def authorize(self, choice, value, states, trace):
        """软件层验证菜单，业务层独立核实跨应用来源、顺序和写许可。"""
        port = self.ports[choice.app]
        if choice.app in ("文件", "写字板"):
            self._ready(states, trace)
        if choice.app == "文件":
            port.authorize(choice.key, value, attachment(self.words, states))
        else:
            port.authorize(choice.key, value)
        if choice.app == "窗口" and port.is_write(choice.key):
            verify_window(self.words, states["窗口"])
        if choice.app == "写字板":
            verify_text(self.words, (value, choice.key), states, trace)
            if "文件" in self.ports and re.search(r"(?:复制|移动).+写字板", self.words):
                if self.ports["文件"].check_order(attachment(self.words, states)):
                    raise ValueError("应先完成文件操作")
        if choice.app == "文件" and "写字板" in self.ports and re.search(r"写字板.+(?:然后|接着|再把).*(?:复制|移动)", self.words):
            self._document_done(states, trace)

    def _ready(self, states, trace):
        """写入前按同一来源和指定访问顺序检查读数。"""
        ready(self.words, states, trace)

    def _document_done(self, states, trace):
        """有正文、选区或顺序未核实时禁止继续。"""
        document_done(self.words, states, trace)

    def answer(self, values, states, trace):
        """完成声明需要独立依据，未成功时保留已经执行的事实。"""
        if values is None:
            return
        for name in ("画布", "专业对象"):
            if name in self.ports:
                self.ports[name].verify_answer(values)
                return
        if "写字板" in self.ports:
            self._document_done(states, trace)
        if "文件" in self.ports and self.ports["文件"].check_order(attachment(self.words, states)):
            raise ValueError("文件尚未全部交付")
        if "窗口" in self.ports and not self.ports["窗口"].writes_verified():
            raise ValueError("仍有窗口操作未核实")
        verify_answer(self.words, values, states, trace)

    def checkpoint(self, index, stop, post):
        """只显示不含窗口内容的进展。"""
        if not self.is_set():
            message = f"已核对 {index} 步，正在检查下一步…"
            self.session.collaboration.note(message)
            post("status", message)

    def before_write(self):
        """原生资源线程写入前再核对，丢弃已撤销的许可。"""
        if not self.ctx:
            raise DesktopError("当前没有可用的写入许可。")
        self.check(self.frame)
        if self.reserve_review:
            self.reserve_review()
        self.ctx.before_write()

    def follow(self, future):
        """已提交的浏览器调用退出后才能释放执行权。"""
        if self.ctx:
            self.ctx.follow(future)

    @contextmanager
    def execution(self, uid, choice, submitted):
        """记录真实的首个写入与回读，未核实的操作保留待查。"""
        session = self.session
        target = next(t for t in self.targets if t[0] == self.ports[choice.app].hwnd)
        session.collaboration.exploring(uid, target, "逐步操作 · " + choice.app)
        ctx = self.ctx = ExecutionContext(uid, self.stop, None, collaboration=session.collaboration,
                                         validate=lambda: self.check(self.frame))
        ctx.on_commit = submitted
        try:
            yield self
            if ctx.submission == "未发出":
                raise DesktopError("未取得实际提交依据。")
            result = ActionResult(uid, "已受理", "已满足")
            self.stats.append(choice.app)
        except BaseException:
            result = ActionResult(uid, ctx.submission, "待核对")
            raise
        finally:
            ctx.drain()
            self.ctx = None
            session.collaboration.finished(result)


def run(session, provider, frame, words, stop, post, fence):
    """由标准文字或双工定稿进入，条件不符沿用已有模式。进入后绝不重放或绕行。"""
    if not requested(session.options, provider, words):
        return False
    if not frame.snapshot or not session.owns(frame.snapshot):
        raise DesktopError("无法核对所选窗口。")
    visual = getattr(session.options, "visual_explore", False)
    grant = Grant(session, frame, words, stop)
    if visual and visual_goal.clearing(words):
        if grant.is_set():
            raise DesktopError("本轮已停止。")
        cleared = resolve("clear_visual_experience")(frame.snapshot, lambda: not grant.is_set())
        post("result" if cleared else "error", "已清除当前软件的探索经验。" if cleared else "未能清除，请检查软件身份和经验文件。")
        return True
    goal = visual_goal.bind(visual_goal.parse(words), session.visual_previous) if visual else None
    if _PRIVATE.search(words) or not goal and _NEVER.search(_QUOTE.sub("", words)):
        raise DesktopError("这条指令包含敏感字段或限制条件，请确认后再分步操作。")
    grant.visual_goal = goal
    try:
        grant.check(frame)
        if goal and (not getattr(provider, "vision", False) or not frame.image):
            raise DesktopError("视觉探索需要有画面权限的视觉模型。")
        post("status", "正在识别窗口和可用操作…")
        grant.ports = resolve("exploration")(frame.snapshot, words, grant)
        engine_type = Workflow
        if "视觉" in grant.ports:
            from nowtime.application.actions.visual import VisualWorkflow
            if not goal or set(grant.ports) != {"视觉"}:
                raise DesktopError("视觉探索仅适用于本轮单个固定窗口。")
            engine_type = VisualWorkflow
        elif goal:
            raise DesktopError("该窗口有专用操作入口，无法用视觉探索代替。")
        engine = engine_type(grant, grant.ports, fence, execution=grant.execution)
        engine.plan(session, provider, frame, words, stop, post)
    except Takeover as exc:
        if not stop.is_set() and not session.closed.is_set():
            session.collaboration.yield_window(None, exc.windows or grant.targets)
        raise Takeover("已让出窗口。请先核对现场，说“交还操作”后重新发令。",
                       windows=exc.windows or grant.targets) from exc
    except DesktopError as exc:
        if grant.deadline and monotonic() >= grant.deadline and not stop.is_set():
            raise DesktopError("视觉探索超时，请先核对已经发出的操作。") from exc
        raise
    finally:
        grant.reserve_review = None
        if "视觉" in grant.ports:
            grant.ports["视觉"].close()
        if not grant.is_set():
            session.collaboration.note(f"已核对 {len(grant.stats)} 步")
    return True
