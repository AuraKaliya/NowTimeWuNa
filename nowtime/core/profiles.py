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
