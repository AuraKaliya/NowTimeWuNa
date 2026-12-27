"""仅注册支持显式纯文字输出的实时音画输入模型。"""

from __future__ import annotations

import base64
import os
import re
import winreg
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image


class LiveError(ValueError):
    """User-visible diagnostic. Never include arbitrary server data."""


def setting(name):
    # Windows broadcasts environment changes to Explorer, not to existing pets.
    if name in os.environ:
        return os.environ[name].strip()
    for hive, path in [
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ]:
        try:
            with winreg.OpenKey(hive, path) as key:
                value, _ = winreg.QueryValueEx(key, name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        except OSError:
            pass
    return ""


class Access:
    """Entered in the connection dialog, never included in Settings or diagnostics."""

    __slots__ = ("key", "workspace", "owner")

    def __init__(self, owner, key, workspace):
        self.owner = owner
        self.key = key
        self.workspace = workspace

    def clear(self):
        self.key = self.workspace = ""


@dataclass(frozen=True)
class Engine:
    name: str
    model: str
    region: str = ""
    access: Access | None = field(default=None, compare=False, repr=False)

    @property
    def workspace(self):
        return self.model.startswith("qwen3.8-")

    @property
    def key(self):
        return "DASHSCOPE_API_KEY"

    def endpoint(self):
        if self not in ENGINES or (self.access and self.access.owner != self):
            raise LiveError("请重新选择实时模型。")
        if self.workspace:
            workspace = (self.access and self.access.workspace) or setting("DASHSCOPE_WORKSPACE_ID")
            if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", workspace):
                raise LiveError("请设置 DASHSCOPE_WORKSPACE_ID，或使用千问 3.5。")
            host = f"{workspace}.{self.region}.maas.aliyuncs.com"
        else:
            host = (
                "dashscope.aliyuncs.com"
                if self.region == "cn-beijing"
                else "dashscope-intl.aliyuncs.com"
            )
        return f"wss://{host}/api-ws/v1/realtime?model={self.model}"

    def connection(self):
        uri = self.endpoint()
        secret = (self.access and self.access.key) or setting(self.key)
        if not re.fullmatch("[!-~]{1,4096}", secret):
            raise LiveError(f"请填入本次密钥，或设置 Windows 环境变量 {self.key}。")
        return uri, {"Authorization": "Bearer " + secret}

    def protocol(self, instructions, tools):
        from nowtime.adapters.models.live.qwen import QwenCodec

        if self not in ENGINES:
            raise LiveError("请重新选择支持文字回复的实时模型。")
        return QwenCodec(instructions, tools)


ENGINES = (
    Engine("千问 3.8 Omni · 北京", "qwen3.8-omni-flash-realtime", "cn-beijing"),
    Engine("千问 3.8 Omni · 新加坡", "qwen3.8-omni-flash-realtime", "ap-southeast-1"),
    Engine("千问 3.5 Omni Plus · 北京", "qwen3.5-omni-plus-realtime", "cn-beijing"),
    Engine("千问 3.5 Omni Plus · 新加坡", "qwen3.5-omni-plus-realtime", "ap-southeast-1"),
)


def video_image(encoded: str) -> str:
    """限制单帧传输大小，避免图像挤占音频输入和操作通道。"""
    budget = 185 * 1024
    data = base64.b64decode(encoded, validate=True)
    with Image.open(BytesIO(data), formats=["JPEG"]) as image:
        if len(data) <= budget and max(image.size) <= 1280 and min(image.size) <= 720:
            return encoded
        im = image.convert("RGB")
        for edge, quality in [(1280, 81), (1080, 73), (900, 66), (640, 52), (480, 40)]:
            size = (edge, edge * 9 // 16)
            im.thumbnail(size if im.width >= im.height else size[::-1], Image.Resampling.BILINEAR)
            out = BytesIO()
            im.save(out, "JPEG", quality=quality)
            if out.tell() <= budget:
                return base64.b64encode(out.getvalue()).decode("ascii")
    raise LiveError("无法压缩当前画面，请选择较小的窗口。")
