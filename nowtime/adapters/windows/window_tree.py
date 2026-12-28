"""Local Win32 selection and opt-in ownership following. No pixels or UIA text here."""

from __future__ import annotations

import ctypes as c
import os
from ctypes import wintypes as w
from dataclasses import dataclass

import comtypes
import pywintypes
import win32api
import win32gui as gui
import win32process

from nowtime.adapters.windows import privacy, window as d
from nowtime.core.observation import DesktopError, FrameMoved

# GetAncestor(GA_PARENT) is physical containment. GW_OWNER is a separate
# relationship, and same-process siblings must never be accepted as owned.
_GA_PARENT = 1
_GA_ROOT = 2
_GW_OWNER = 4
_GW_CHILD = 5
_WS_CAPTION = 0x00C00000
_MDICHILD = 0x40
_IGNORED = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "tooltips_class32",
    "sysshadow",
    "#32768",
    "combolbox",
    "ime",
    "msctfime ui",
    "applicationmanager_desktopshellwindow",
    "dwm",
}
_LEAVES = {
    "edit",
    "button",
    "static",
    "combobox",
    "comboboxex32",
    "listbox",
    "scrollbar",
    "syslink",
    "msctls_statusbar32",
    "msctls_progress32",
    "toolbarwindow32",
    "rebarwindow32",
    "systabcontrol32",
    "systreeview32",
    "syslistview32",
    "sysheader32",
    "syspager",
    "directuihwnd",
    "msctls_updown32",
    "msctls_trackbar32",
}
_HOSTS = {
    "#32770": "对话框",
    "mdiclient": "文档区",
    "shelldll_defview": "文件视图",
    "chrome_renderwidgethosthwnd": "网页内容",
    "internet explorer_server": "网页内容",
    "windows.ui.core.corewindow": "应用内容",
    "applicationframeinputsitewindow": "应用内容",
    "cef-browser-window": "网页内容",
    "windows.ui.composition.desktopwindowcontentbridge": "应用内容",
    "microsoft.ui.content.desktopchildsitebridge": "应用内容",
}
_BAD_TITLES = {"运行", "run", "program manager", "windows 安全中心", "windows security"}
_ERRORS = (OSError, pywintypes.error)
_SKIP = (DesktopError, *_ERRORS)

_kernel = c.WinDLL("kernel32", use_last_error=True)


class _Entry(c.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("usage", w.DWORD),
        ("pid", w.DWORD),
        ("heap", c.c_size_t),
        ("mod", w.DWORD),
        ("threads", w.DWORD),
        ("parent", w.DWORD),
        ("priority", w.LONG),
        ("flags", w.DWORD),
        ("file", w.WCHAR * 260),
    ]


_kernel.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
_kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
_kernel.CloseHandle.argtypes = [w.HANDLE]
for _fn in (_kernel.Process32FirstW, _kernel.Process32NextW):
    _fn.argtypes = [w.HANDLE, c.POINTER(_Entry)]
_kernel.GetProcessTimes.argtypes = [w.HANDLE, *([c.POINTER(w.FILETIME)] * 4)]
_kernel.GetSystemTimeAsFileTime.argtypes = [c.POINTER(w.FILETIME)]


def _parents():
    """Collect parent PID links only. No titles, arguments or executable paths."""
    handle = _kernel.CreateToolhelp32Snapshot(2, 0)
    if not handle or handle == c.c_void_p(-1).value:
        return {}
    try:
        entry = _Entry()
        entry.size = c.sizeof(entry)
        links = {}
        more = _kernel.Process32FirstW(handle, c.byref(entry))
        while more:
            links[entry.pid] = entry.parent
            more = _kernel.Process32NextW(handle, c.byref(entry))
        return links
    finally:
        _kernel.CloseHandle(handle)


def _ticks(ft):
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _now():
    stamp = w.FILETIME()
    _kernel.GetSystemTimeAsFileTime(c.byref(stamp))
    return _ticks(stamp)


def process(pid):
    if not pid or pid == os.getpid():
        raise DesktopError("无法选择桌宠自身或系统窗口。")
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        buf = c.create_unicode_buffer(2048)
        size = w.DWORD(len(buf))
        if not d._query_path(int(handle), 0, buf, c.byref(size)):
            raise DesktopError("无法核对窗口来源。")
        exe = os.path.splitext(os.path.basename(buf.value))[0]
        if exe.casefold() in d._UNSAFE_EXES or d._SECRET.search(exe):
            raise DesktopError("请手动操作此应用。")
        times = [w.FILETIME() for _ in range(4)]
        if not _kernel.GetProcessTimes(int(handle), *(c.byref(x) for x in times)):
            raise DesktopError("无法核对应用的启动时间。")
        return _ticks(times[0]), d._clean(exe, 32)
    finally:
        handle.Close()


def _pid(hwnd):
    return win32process.GetWindowThreadProcessId(hwnd)[1]


def _chain(hwnd):
    """Selected child first, root last. Never walk into an owner's desktop."""
    root = gui.GetAncestor(hwnd, _GA_ROOT)
    chain = []
    while hwnd and len(chain) < 40 and hwnd not in chain:
        chain.append(hwnd)
        if hwnd == root:
            return tuple(chain)
        hwnd = gui.GetAncestor(hwnd, _GA_PARENT)
    raise DesktopError("无法核对子窗口所属范围。")


def _eligible_child(hwnd, root):
    cls = gui.GetClassName(hwnd).casefold()
    # Avoid reading edit values and turning individual leaf controls into windows.
    if (
        cls in _LEAVES
        or cls in _IGNORED
        or cls.startswith("richedit")
        or any(cls.startswith("windowsforms10." + name + ".") for name in _LEAVES)
    ):
        return False
    x, y, r, b = gui.GetClientRect(hwnd)
    if r - x < 56 or b - y < 32:
        return False
    return bool(
        cls in _HOSTS
        or gui.GetWindow(hwnd, _GW_CHILD)
        or _pid(hwnd) != _pid(root)
        or gui.GetWindowLong(hwnd, -20) & _MDICHILD
        or gui.GetWindowLong(hwnd, -16) & _WS_CAPTION == _WS_CAPTION
        or (
            r - x >= 150
            and b - y >= 85
            and any(
                tok in cls
                for tok in ("pane", "view", "host", "canvas", "frame", "render", "content", "surface")
            )
        )
    )


def _caption(hwnd):
    raw = gui.GetWindowText(hwnd)
    title = d._clean(raw, 180)
    if privacy.private_title(raw) or privacy.private_title(title):
        raise privacy.Hidden()
    if title.casefold() in _BAD_TITLES:
        raise DesktopError("此窗口可能包含敏感内容，请更换窗口。")
    return title


def _owners(hwnd):
    seen = set()
    while len(seen) < 24:
        hwnd = gui.GetWindow(hwnd, _GW_OWNER)
        if not hwnd:
            return
        if hwnd in seen:
            break
        seen.add(hwnd)
        yield hwnd
    raise DesktopError("无法核对弹窗所属应用。")


def _identity(hwnd, *, disabled=False):
    if type(hwnd) is not int or not hwnd or not gui.IsWindow(hwnd):
        raise DesktopError("窗口已关闭，请重新选择。")
    path = _chain(hwnd)
    root = path[-1]
    names = {}
    for item in path:
        cls = gui.GetClassName(item).casefold()
        if cls in _IGNORED or (item == root and cls == "windows.ui.core.corewindow"):
            raise DesktopError("此类窗口不能共享。")
        if (not gui.IsWindowVisible(item) or gui.IsIconic(item)
                or (not disabled and not gui.IsWindowEnabled(item)) or d._user.IsHungAppWindow(item)):
            raise d.Unavailable("原窗口已最小化、隐藏或暂时无响应。")
        pid = _pid(item)
        if pid not in names:
            names[pid] = process(pid)
    cloaked = w.DWORD()
    d._dwm.DwmGetWindowAttribute(root, 14, c.byref(cloaked), c.sizeof(cloaked))
    if cloaked.value:
        raise d.Unavailable("该窗口位于其他桌面或已隐藏。")
    if hwnd != root and not _eligible_child(hwnd, root):
        raise DesktopError("请选择控件所属窗口。")
    owners = tuple(_owners(root))
    for parent in owners:
        if gui.GetClassName(parent).casefold() in _IGNORED:
            raise DesktopError("无法共享此系统弹窗。")
        parent_pid = _pid(parent)
        if parent_pid not in names:
            names[parent_pid] = process(parent_pid)
        _caption(parent)
    d._rect(hwnd)  # Exclude invisible sizing surfaces and unusable placeholder HWNDs.
    title = _caption(root)
    root_pid = _pid(root)
    if not title:
        if not (
            owners
            or gui.GetClassName(root) == "#32770"
            or gui.GetWindowLong(root, -16) & _WS_CAPTION == _WS_CAPTION
        ):
            raise DesktopError("无法识别无标题的浮窗。")
        title = f"{names[root_pid][1]} · {'弹窗' if owners else '无标题窗口'}"
    pid = _pid(hwnd)
    if hwnd != root:
        cls = gui.GetClassName(hwnd).casefold()
        # Only window captions, never GetWindowText on arbitrary child controls.
        label = _caption(hwnd) if gui.GetWindowLong(hwnd, -16) & _WS_CAPTION == _WS_CAPTION else ""
        if not label:
            label = _HOSTS.get(cls, "内嵌区域")
            if len(path) > 2:
                label += f"（第 {len(path) - 1} 层）"
        if pid != root_pid:
            label = f"子进程 · {label}"
        title = f"{title} › {label}"
    return pid, title


def identify(hwnd, *, disabled=False):
    try:
        return _identity(hwnd, disabled=disabled)
    except _ERRORS as exc:
        raise DesktopError("无法核对目标应用，请检查窗口是否已关闭或权限不同。") from exc


def _tops():
    handles = []
    gui.EnumWindows(lambda hwnd, _: handles.append(hwnd) or True, None)
    return handles


def list_windows():
    windows = []

    def add(hwnd, _=None):
        try:
            if not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd):
                return True
            _, title = identify(hwnd)
            windows.append((hwnd, title))
        except _SKIP:
            pass
        return True

    for hwnd in _tops():
        before = len(windows)
        add(hwnd)
        if len(windows) == before:
            continue

        def child(item, _, root=hwnd):
            try:
                if gui.IsWindowVisible(item) and _eligible_child(item, root):
                    add(item)
            except _SKIP:
                pass
            return True

        try:
            gui.EnumChildWindows(hwnd, child, None)
        except _ERRORS:
            continue
    return windows


def _child_chain(links, child, ancestor, start, ancestor_born):
    """A process is new only if it and every intermediate link are alive and ordered."""
    trail = []
    while child and child != ancestor and len(trail) < 24:
        if child in trail:
            return False
        trail.append(child)
        child = links.get(child)
    if child != ancestor or not trail:
        return False
    prev = ancestor_born
    for pid in reversed(trail):
        born, _ = process(pid)
        if born < prev:
            return False
        prev = born
    return prev >= start


@dataclass(frozen=True)
class _Scope:
    hwnd: int
    pid: int
    title: str


class Fixed:
    """固定单窗和组合中的每个固定成员都要在采集前后匹配原进程及父链。"""

    def __init__(self, source):
        self.source = source
        self.binding = None

    def verify(self):
        """窗口标题仍由采集器逐帧复查。缺帧不得重置已建立的绑定。"""
        s = self.source
        try:
            if _pid(s.hwnd) != s.pid:
                raise DesktopError("共享窗口已关闭或进程已改变，请重新选择。")
            binding = process(s.pid)[0], _chain(s.hwnd), gui.GetClassName(s.hwnd)
        except _ERRORS as exc:
            raise DesktopError("无法核对原窗口，请重新选择。") from exc
        if self.binding is None:
            self.binding = binding
        elif self.binding != binding:
            raise DesktopError("原应用实例或窗口归属已改变，请重新选择。")


class Family:
    """Explicit, per-watch grant for the selected window's own dialogs and new child processes."""

    def __init__(self, hwnd, pid, title):
        self.start = _now()
        self.origin = _Scope(hwnd, pid, title)
        try:
            self.born, exe = process(pid)
            # Shared shell and browser processes also launch unrelated apps.
            self._requires_owner = exe.casefold() in {
                "explorer",
                "chrome",
                "msedge",
                "firefox",
                "brave",
                "opera",
                "applicationframehost",
            }
            self.path = _chain(hwnd)
            self._selected = self.origin
            # 保留最初的出生时间和父链。首次 resolve 与后续采样都先核对授权。
            try:
                self._validate()
            except FrameMoved:
                pass
        except _ERRORS as exc:
            raise DesktopError("无法核对所选窗口及其父进程。") from exc

    def _validate(self):
        s = self.origin
        pid, title = identify(s.hwnd, disabled=True)
        if (
            pid != s.pid
            or not d.same_title(title, s.title)
            or process(pid)[0] != self.born
            or _chain(s.hwnd) != self.path
        ):
            raise DesktopError("所选窗口的来源或内容已经改变，请重新选择。")

    def resolve(self):
        try:
            return self._resolve()
        except _ERRORS as exc:
            raise FrameMoved("窗口正在切换。") from exc

    def _resolve(self):
        self._validate()
        s = self.origin
        links = None
        children = {}
        disabled = not all(gui.IsWindowEnabled(h) for h in self.path)

        def authorized_child(pid):
            # A pane of a shared host process cannot authorize its host's new apps.
            nonlocal links
            if pid == s.pid or (len(self.path) > 1 and _pid(self.path[-1]) == s.pid):
                return False
            if links is None:
                links = _parents()
            if pid not in children:
                children[pid] = _child_chain(links, pid, s.pid, self.start, self.born)
            return children[pid]

        candidates = []
        selected = self._selected
        foreground = gui.GetForegroundWindow()
        # Enabled owned windows are independent top-level HWNDs. A disabled
        # parent remains an identity anchor until its modal window disappears.
        for hwnd in _tops():
            try:
                if (
                    hwnd == s.hwnd
                    or not gui.IsWindowVisible(hwnd)
                    or gui.IsIconic(hwnd)
                    or not gui.IsWindowEnabled(hwnd)
                    or gui.GetWindowLong(hwnd, -20) & 0x08000000  # WS_EX_NOACTIVATE overlay
                ):
                    continue
                pid = _pid(hwnd)
                owners = tuple(_owners(hwnd))
                owned = s.hwnd in owners
                # Do not fall through to a different child during a modal switch.
                if (disabled or pid == s.pid or self._requires_owner) and not owned:
                    continue
                if pid != s.pid and not authorized_child(pid):
                    continue
                # A spoofed or unrelated intermediate owner does not confer a grant.
                branch = owners[: owners.index(s.hwnd)] if owned else owners
                if any(
                    not (owned and owner_pid == s.pid) and not authorized_child(owner_pid)
                    for owner_pid in map(_pid, branch)
                ):
                    continue
                try:
                    _, title = identify(hwnd)
                except DesktopError:
                    if owned and not gui.IsWindowEnabled(s.hwnd):
                        raise
                    continue
                priority = (
                    int(owned),
                    len(owners),
                    int(hwnd == foreground),
                    int(hwnd == selected.hwnd),
                )
                candidates.append((priority, _Scope(hwnd, pid, title)))
            except _ERRORS:
                continue
        if candidates:
            candidate = max(candidates, key=lambda p: p[0])[1]
            if candidate.hwnd == selected.hwnd and (
                candidate.pid != selected.pid or not d.same_title(candidate.title, selected.title)
            ):
                raise DesktopError("子窗口内容已变化，请重新选择。")
        else:
            if disabled or not all(gui.IsWindowEnabled(h) for h in self.path):
                raise FrameMoved("正在等待对话框显示。")
            candidate = s
        self._selected = candidate
        return candidate.hwnd, candidate.pid, candidate.title

    def sample(self, api, vision, stop, *, observe):
        """以本次调用提供的采集器取帧，再回读所选窗口身份。"""
        d._checkpoint(stop)
        hwnd, pid, title = self.resolve()
        try:
            snap = observe(api, hwnd, vision, expected=_Scope(hwnd, pid, title), stop=stop)
        except (*_SKIP, comtypes.COMError):
            d._checkpoint(stop)
            if (hwnd, pid, title) != self.resolve():
                raise FrameMoved("采集期间窗口切换。") from None
            raise
        if (hwnd, pid, title) != self.resolve():
            raise FrameMoved("采集期间窗口切换。")
        return snap
