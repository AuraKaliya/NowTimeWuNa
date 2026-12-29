"""Request construction and streaming. No widgets, persistent logs or execution privileges."""

import json
import re
import threading
from dataclasses import dataclass
from collections.abc import Callable

from nowtime.application.ports.registry import resolve as service
from nowtime.application.conversation import awareness
from nowtime.core import observation as desktop
from nowtime.application.ports import models as providers
from nowtime.application.conversation.awareness import context as context
from nowtime.core.profiles import Provider

from nowtime.core.actions import Plan
from nowtime.application.actions.evidence import advice_only, model_answer
from nowtime.core.operations import FILES, REVIEWED, CONTROLS


def proposal(snap, action, *, autonomous=False):
    """共用同一动作契约，区分文件拖放与画布拖动。"""
    from nowtime.application.actions.targets import bind_target

    if autonomous:
        action = bind_target(snap, action)
    kind = action.get("type")
    if (autonomous and kind in REVIEWED) or (not autonomous and kind in CONTROLS):
        raise desktop.DesktopError("当前授权模式不支持该操作。")
    if kind in ("scroll", "hscroll") and "id" in action and not autonomous:
        raise desktop.DesktopError("按控件滚动仅适用于后台操作。")
    if kind == "key" and ("id" in action) != autonomous:
        raise desktop.ActionParameterError("后台选择文字须指定编辑框 id，逐步确认按键仅作用于当前焦点。")
    if kind == "rename":
        raise desktop.ActionParameterError("重命名需要用户直接指定新文件名。")
    if kind in FILES and not autonomous:
        raise desktop.DesktopError("文件任务需要启用自主操作。")
    if "folder" in action:
        raise desktop.ActionParameterError("请按当前画面的 to_id 指定目标目录。")
    plan = Plan(snap, action, service("actions").describe(snap, action))
    from nowtime.application.ports.registry import resolve

    return resolve("actions").propose(plan, autonomous)


def conversation(name, history, question):
    style = "文字回复默认简短，必要时分行。"
    prompt = (
        f"你是桌面上的 Live2D 小伙伴「{name}」。用用户的语言，像朋友一样自然交谈，"
        f"{style}用纯文本，少用标记。"
        "这次是普通聊天，无法看到屏幕或实际操作电脑。"
        "若用户需要观察或操作软件，提醒他打开「实时协作」选择共享范围和操作权限。"
        "不要声称执行了任何动作。"
    )
    return [
        {"role": "system", "content": prompt},
        *history[-16:],
        {"role": "user", "content": question},
    ]


def chat(provider, messages, stop, post):
    whole = ""
    for token in providers.stream(provider, messages, stop):
        if stop.is_set():
            return
        if len(whole) + len(token) > 16000:
            raise ValueError("回复较长，请分段提问。")
        whole += token
        post("chunk", token)
    if not stop.is_set():
        post("finish", whole.strip())


def parse_action(answer):
    if answer.strip().startswith("\x60\x60\x60"):
        answer = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", answer.strip(), flags=re.I)
    try:
        action = json.loads(answer)
    except ValueError:
        action = None
    if not isinstance(action, dict) or not isinstance(action.get("type"), str):
        raise ValueError("模型没有给出单步动作，请换个说法重试。")
    if action["type"] in ("done", "clarify"):
        if (
            set(action) != {"type", "text"}
            or not isinstance(action["text"], str)
            or not action["text"].strip()
        ):
            raise ValueError("没有可核实的结果。")
    return action


@dataclass(frozen=True)
class Followup:
    """一次补充的语义结果。不能携带动作、授权或替代用户输入。"""

    kind: str
    text: str = ""

    @property
    def continues(self):
        """只有这些判断可能需要新现场，实际能否恢复仍由会话核对。"""
        return self.kind in {"update", "readonly", "resume"}


def followup(provider, messages, stop):
    """对已提交的补充只做文字判断，严格拒绝夹带动作或不完整的回答。"""
    if stop.is_set():
        return None
    answer = ""
    for chunk in providers.stream(provider, messages, stop):
        if stop.is_set():
            return None
        answer += chunk
        if len(answer) > 1500:
            raise ValueError("补充判断过长，已停止。")
    if stop.is_set():
        return None
    data = parse_action(answer)
    kind = data["type"]
    if kind in {"update", "readonly", "pause", "end", "new", "progress", "ignore"} and set(data) == {"type"}:
        return Followup(kind)
    if kind in {"clarify", "aside", "resume"}:
        key = "quote" if kind == "resume" else "text"
        text = data.get(key)
        if set(data) == {"type", key} and isinstance(text, str) and 0 < len(text.strip()) <= 600:
            return Followup(kind, text.strip())
    raise ValueError("无法核对这次补充，未读取新画面。")


def _proposal(provider, messages, snap, steps, stop, post, *, autonomous=False, repair=True,
              frame=None, question="", task=False, read_only=False):
    answer = ""
    for s in providers.stream(provider, messages, stop):
        if stop.is_set():
            return
        answer += s
        if len(answer) > 3000:
            raise ValueError("动作提议过长，已停止。")
    if stop.is_set():
        return
    action = parse_action(answer)
    if action["type"] == "clarify":
        if not task or len(action["text"]) > 600:
            raise ValueError("本次请求无法接纳该追问。")
        post("clarify", action["text"].strip())
        return
    if read_only and action["type"] != "done":
        raise desktop.DesktopError("只读任务不能执行操作。")
    if autonomous and action == {"type": "check_activity"}:
        post("check_activity", None)
        return
    if action["type"] == "done":
        post("result", model_answer(action["text"].strip()[:600], frame, steps, question))
        return
    if advice_only(question):
        raise desktop.DesktopError("本轮仅作说明，未执行操作。")
    try:
        item = proposal(snap, action, autonomous=autonomous)
    except desktop.ActionParameterError as exc:
        if not repair or not autonomous or stop.is_set():
            raise
        correction = {"role": "user", "content": f"上一步未发出。请只纠正动作字段。{exc}"}
        return _proposal(provider, [*messages, correction], snap, steps, stop, post,
                         autonomous=True, repair=False, frame=frame, question=question, task=task)
    if steps and item.summary == steps[-1] and item.action["type"] in {"type", "click", "drag", "move", "copy", "open"}:
        raise ValueError("刚执行过相同动作，已停止重复操作。请检查窗口。")
    if not stop.is_set():
        post("proposal", item)


def live(
    provider: Provider,
    frame,
    history,
    question: str,
    dialogue: list[dict],
    steps: list[str],
    mode: str,
    stop: threading.Event,
    post: Callable,
    *, task=False,
):
    """Process an immutable, already-authorized frame. Never capture or execute input here."""
    if stop.is_set():
        return
    messages = awareness.messages(frame, history, question, dialogue, steps, mode, provider.vision, task=task)
    if stop.is_set():
        return
    if mode == "chat" and not task:
        chat(provider, messages, stop, post)
    elif mode in ("act", "chat"):
        post("status", "正在分析窗口…")
        _proposal(provider, messages, frame.snapshot, steps, stop, post, autonomous=frame.autonomous,
                  frame=frame, question=question, task=task, read_only=mode == "chat")
    elif mode == "alert":
        result = ""
        if messages is not None:
            answer = ""
            for token in providers.stream(provider, messages, stop):
                if stop.is_set():
                    return
                answer += token
                if len(answer) > 400:
                    break
            else:
                result = awareness.notice(answer, dialogue)
        if not stop.is_set():
            post("alert", result)
