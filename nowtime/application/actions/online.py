"""逐步任务与视觉定位共用的结构化模型请求、预算检查和响应解析。"""

import json
from time import monotonic

from nowtime.application.conversation import turns
from nowtime.core.observation import DesktopError
from nowtime.core.profiles import ProviderError, TransientProviderError


def unique(pairs):
    """禁止重复字段覆盖先前的动作或参数。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("模型字段重复")
        result[key] = value
    return result


class StructuredRequests:
    """受限在线请求。调用方必须明示允许的规划与复核协议。"""

    planning = ()
    reviewing = ()

    def __init__(self, guard):
        self.guard = guard
        self.calls = []
        self.verdict = None

    def check_budget(self):
        """子类可限制真实请求次数，包含补发。"""

    def request(self, provider, frame, prompt, data, stop, *, pictures=(), bound_words=None):
        """使用实际配置的流接口。只在收到完整、唯一且有界的结构后接受决策。"""
        body = json.dumps(data, ensure_ascii=False, allow_nan=False)
        if len(body.encode("utf8")) > 32000 or prompt not in self.planning + self.reviewing:
            raise DesktopError("在线请求超出授权范围。")
        content = body
        if pictures:
            # 普通规划只发送原有文字。图片由单窗视觉端口按帧生成，禁止夹带 URL。
            options = self.guard.options
            if (not getattr(options, "visual_explore", False) or not options.source.vision
                    or not getattr(provider, "vision", False) or not frame.image
                    or not 1 <= len(pictures) <= 6 or sum(map(len, pictures)) > 9_000_000
                    or any(not isinstance(p, str) or not p.startswith("/9j/") for p in pictures)):
                raise DesktopError("视觉证据超出本次共享范围或图像预算。")
            content = [{"type": "text", "text": body}]
            content.extend({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + p}}
                           for p in pictures)
        messages = [{"role": "system", "content": prompt}, {"role": "user", "content": content}]
        for attempt in range(2):
            if stop.is_set():
                raise DesktopError("本轮已停止。")
            self.check_budget()
            self.guard.check_words(data["用户原话"] if bound_words is None else bound_words)
            self.guard.check(frame)
            began = monotonic()
            response = ""
            audit = {"用途": "核验" if prompt in self.reviewing else "规划"}
            try:
                for text in turns.providers.stream(provider, messages, stop):
                    if stop.is_set() or len(response) + len(text) > 3000:
                        raise DesktopError("在线请求取消或回复超限。")
                    response += text
                if stop.is_set() or not response.strip():
                    raise DesktopError("未收到完整模型决策。")
                break
            except ProviderError as exc:
                audit["异常"] = type(exc).__name__
                if attempt or response or not isinstance(exc, TransientProviderError):
                    raise
            finally:
                audit.update(耗时毫秒=round(1000*(monotonic()-began)), 回复长度=len(response))
                self.calls.append(audit)
            # 只补发本次没有返回内容的模型请求，绝不重新进入桌面调度。
            if stop.wait(.25):
                raise DesktopError("本轮已停止。")
        raw = response.strip()
        if raw.startswith('```') and raw.endswith('```'):
            raw = raw[3:-3].removeprefix("json").strip()
        item = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(item, dict):
            raise ValueError("需要单个决策对象")
        return item
