"""窗口句柄、来源、标题与客户区的基础查询。"""

from __future__ import annotations
import ctypes as c
import re
import threading
import time
import unicodedata
from ctypes import wintypes as w
import win32gui as gui
from nowtime.core.observation import DesktopError, FrameMoved


_user = c.WinDLL("user32", use_last_error=True)
_user.SetThreadDpiAwarenessContext.restype = c.c_void_p
_user.SetThreadDpiAwarenessContext.argtypes = [c.c_void_p]
_user.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
_user.IsHungAppWindow.argtypes = [w.HWND]
_dwm = c.WinDLL("dwmapi")
_dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, c.c_void_p, w.DWORD]
_query_path = c.WinDLL("kernel32").QueryFullProcessImageNameW
_query_path.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]


# Negative filters are defense in depth. Review is essential for custom-rendered
# controls, for which Windows may expose neither the text nor the semantic role.
_UNSAFE_EXES = {
    "cmd",
    "powershell",
    "powershell_ise",
    "pwsh",
    "windowsterminal",
    "conhost",
    "openconsole",
    "wezterm-gui",
    "mintty",
    "alacritty",
    "regedit",
    "taskmgr",
    "mmc",
    "credentialuibroker",
    "keepass",
    "keepassxc",
    "1password",
    "bitwarden",
    "consent",
    "logonui",
    "terminal",
    "mstsc",
    "vmconnect",
    "nowtimeworkspace",  # 工作桌面查看器不进入主端选窗和整屏共享。
    "wsl",
    "rundll32",
}
_SECRET = re.compile(
    r"密码|口令|密钥|令牌|验证码|助记词|私钥|银行卡|安全码|password|passcode|passphrase|"
    r"\b(?:api[_ -]?key|secret|token|private[_ -]?key|otp|cvv|pin code|security code)\b|"
    r"sk-[a-z0-9_-]{12,}|bearer\s+\S{8,}",
    re.I,
)


def _clean(value, limit=96):
    """裁剪用于窗口身份和控件显示的文本。"""
    plain = "".join(
        ch if not unicodedata.category(ch).startswith("C") else " " for ch in str(value or "")[:1024]
    )
    return " ".join(plain.split())[:limit]


def same_title(a: str, b: str) -> bool:
    """仅允许未保存标记变化，避免把其他页面当作原始窗口。"""
    from nowtime.adapters.apps.krita import modified_title
    return (
        a == b
        or (a.startswith("*") and a[1:].lstrip() == b)
        or (b.startswith("*") and b[1:].lstrip() == a)
        or modified_title(a, b) or modified_title(b, a)
    )


class Unavailable(FrameMoved):
    """原窗口仍存在，但当前状态不能采样。"""


def _rect(hwnd):
    """观察与执行均使用目标窗口的物理像素，避免跨线程 DPI 虚拟化。"""
    old = _user.SetThreadDpiAwarenessContext(-4)
    try:
        x, y = gui.ClientToScreen(hwnd, (0, 0))
        _, _, width, height = gui.GetClientRect(hwnd)
    finally:
        if old:
            _user.SetThreadDpiAwarenessContext(old)
    if width < 8 or height < 8:
        raise Unavailable("窗口太小，请调整大小。")
    return x, y, x + width, y + height


def _checkpoint(stop: threading.Event | None, delay=0.0):
    """在等待前后核对任务是否已取消。"""
    if stop is None:
        if delay:
            time.sleep(delay)
    elif stop.is_set() or (delay and stop.wait(delay)):
        raise DesktopError("操作已取消。")
