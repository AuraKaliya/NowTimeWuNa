"""Request construction and streaming. No widgets, persistent logs or execution privileges."""

import json
import re
import threading
from collections.abc import Callable

from nowtime.application.ports.registry import resolve as service
from nowtime.application.conversation import awareness
from nowtime.core import observation as desktop
from nowtime.application.ports import models as providers
from nowtime.application.ports.observation import observe
from nowtime.application.conversation.awareness import context as context
from nowtime.core.profiles import Provider

from nowtime.core.actions import Target, Plan
from nowtime.application.actions.evidence import advice_only, model_answer
from nowtime.core.operations import FILES, REVIEWED, CONTROLS


def proposal(snap, action, *, autonomous=False):
    """在三种会话中共享同一动作契约，区分文件拖放与画布拖动。"""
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


def conversation(name, history, question, *, text_reply=False):
    style = "文字回复默认简短，必要时分行。" if text_reply else "回答适合说出来，默认简短，必要时详细。"
    prompt = (
        f"你是桌面上的 Live2D 小伙伴「{name}」。用用户的语言，像朋友一样自然交谈，"
        f"{style}用纯文本，少用标记。"
        "这次是普通聊天，无法看到屏幕或实际操作电脑。"
        "若用户需要观察或操作软件，提醒他单击下方的「实时」选择共享范围和操作模式。"
        "不要声称执行了任何动作。"
    )
    return [
        {"role": "system", "content": prompt},
        *history[-16:],
        {"role": "user", "content": question},
    ]


def segments(buffer, final=False, *, first=False):
    parts = re.split(r"(?<=[。！？!?\n；])|(?<=\.)(?=\s)", buffer)
    tail = parts.pop()
    if first and not parts and not final:
        # Give TTS a useful clause as soon as possible. Keep decimals and URLs intact.
        found = re.search(r"[，：；]|,(?=\s)", tail[5:])
        if found:
            end = 6 + found.start()
            parts.append(tail[:end])
            tail = tail[end:]
        elif len(tail) >= 30:
            end = tail.rfind(" ", 12, 30) + 1
            if not end and re.fullmatch(r"[\u3400-\u9fff]{26}", tail[:26]):
                end = 26
            if end:
                parts.append(tail[:end])
                tail = tail[end:]
    while len(tail) > 80:
        cut = max(tail.rfind("，", 16, 80), tail.rfind(" ", 16, 80)) + 1 or 74
        parts.append(tail[:cut])
        tail = tail[cut:]
    if final:
        parts.append(tail)
        tail = ""
    return [p.strip() for p in parts if p.strip()], tail


def speakable(text):
    text = re.sub(r"https?://\S+", "链接", text)
    return re.sub(r"[*#_\x60~]", "", text).strip()


def chat(provider, messages, stop, post):
    whole = tail = ""
    first = True
    for token in providers.stream(provider, messages, stop):
        if stop.is_set():
            return
        if len(whole) + len(token) > 16000:
            raise ValueError("回复较长，请分段提问。")
        whole += token
        post("chunk", token)
        ready, tail = segments(tail + token, first=first)
        for sentence in ready:
            if stop.is_set():
                return
            fragment = speakable(sentence)
            if fragment:
                post("say", fragment)
                first = False
    if not stop.is_set():
        if tail.strip():
            post("say", speakable(tail))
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
    if action["type"] == "done":
        if (
            set(action) != {"type", "text"}
            or not isinstance(action["text"], str)
            or not action["text"].strip()
        ):
            raise ValueError("没有可核实的结果。")
    return action


def plan(
    provider: Provider,
    target: Target,
    goal: str,
    steps: list[str],
    stop: threading.Event,
    post: Callable,
):
    if stop.is_set():
        return
    snap = observe(target, stop)
    if stop.is_set():
        return
    post("status", "正在分析窗口…")
    task = json.dumps({"用户目标": goal, "已经执行的步骤": steps}, ensure_ascii=False)
    observation = task + "\n本次观察数据：\n" + snap.text
    content = observation
    if snap.image:
        content = [
            {"type": "text", "text": observation},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + snap.image}},
        ]
    messages = [
        {"role": "system", "content": service("observation").ACTION_PROMPT},
        {"role": "user", "content": content},
    ]
    _proposal(provider, messages, snap, steps, stop, post)


def _proposal(provider, messages, snap, steps, stop, post, *, autonomous=False, repair=True, frame=None, question=""):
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
                         autonomous=True, repair=False, frame=frame, question=question)
    if steps and item.summary == steps[-1] and item.action["type"] in {"type", "click", "drag", "move", "copy", "open"}:
        raise ValueError("刚执行过相同动作，已停止重复操作。请检查窗口。")
    if not stop.is_set():
        post("proposal", item)


def narrate(plan: Plan) -> str:
    """Speak only a local description, never window labels, typed content or JSON."""
    action = plan.action
    if action["type"] == "scroll":
        return "往上滚动。" if action["steps"] > 0 else "往下滚动。"
    return {
        "click": "我来点一下。",
        "drag": "正在拖动。",
        "open": "正在打开项目。",
        "move": "正在移动项目。",
        "copy": "正在复制文件。",
        "rename": "正在更改文件名。",
        "type": "正在输入。",
        "key": "我来按键。",
    }.get(action["type"], "")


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
):
    """Process an immutable, already-authorized frame. Never capture or execute input here."""
    if stop.is_set():
        return
    messages = awareness.messages(frame, history, question, dialogue, steps, mode, provider.vision)
    if stop.is_set():
        return
    if mode == "chat":
        chat(provider, messages, stop, post)
    elif mode == "act":
        post("status", "正在分析窗口…")
        _proposal(provider, messages, frame.snapshot, steps, stop, post, autonomous=frame.autonomous,
                  frame=frame, question=question)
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
