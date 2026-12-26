"""模型服务的配置值与可显示异常。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    model: str
    key_env: str
    vision: bool = False


class ProviderError(RuntimeError):
    """An error safe to display to the user. Never include credentials or response bodies."""


class TransientProviderError(ProviderError):
    """短暂的服务或传输中断。能否重试由调用方依据已收到的内容和取消状态判断。"""


LOCAL_VISION = Provider("本机 Qwen3-VL", "http://127.0.0.1:18327/v1", "Qwen3-VL-2B-Instruct", "", True)
