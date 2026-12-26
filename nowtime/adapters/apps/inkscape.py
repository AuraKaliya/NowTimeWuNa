"""Inkscape 的 GTK 顶层工具点击。只处理已核实的单个工具，无菜单、拖动或全局输入。"""

from time import perf_counter

import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.windows import background, controls, foreground as d, input_focus, window_tree
from nowtime.core.observation import DesktopError, Takeover


_CLASS = "gdkWindowToplevel"
# 只由单一桌面输入执行锁保护，键不含标题、文档路径或用户数据。
_pending = {}
_UNRESOLVED = ("无法核实 Inkscape 上次点击已释放，已暂停这个窗口的操作。"
               "请检查作品并保存需要保留的内容，重新启动 Inkscape 后再共享。")


def require_idle(snap):
    """旧队列里的按下不能撤回。仅在同一窗口已核实释放或原进程已更换后解除限制。"""
    key = snap.pid, snap.hwnd
    if key in _pending:
        if window_tree.process(snap.pid) == _pending[key]:
            raise Takeover(_UNRESOLVED)
        del _pending[key]


def owner(snap):
    """只匹配已核实的原生主窗和进程，不根据应用标题或文档猜测输入通道。"""
    identity = window_tree.process(snap.pid)
    if identity[1].casefold() != "inkscape":
        return None
    if gui.GetClassName(snap.hwnd) != _CLASS or d.foreground_root(snap.hwnd) != snap.hwnd:
        raise DesktopError("未核实这个 Inkscape 窗口的输入方式，未发送操作。")
    return identity


def _probe(hwnd):
    """先检查目标线程能及时处理空消息。探活本身不能证明输入已经处理。"""
    try:
        ok, _ = gui.SendMessageTimeout(hwnd, wc.WM_NULL, 0, 0,
                                       wc.SMTO_ABORTIFHUNG | wc.SMTO_BLOCK | 0x20, 80)
    except (OSError, gui.error) as exc:
        raise DesktopError("Inkscape 暂未响应，未发送点击。") from exc
    if not ok:
        raise DesktopError("Inkscape 暂未响应，未发送点击。")


def _post(hwnd, pressed, point):
    """仅向本窗口投递左键消息。pywin32 成功时返回 None，系统明确拒绝时抛出异常。"""
    try:
        result = gui.PostMessage(hwnd, wc.WM_LBUTTONDOWN if pressed else wc.WM_LBUTTONUP,
                                 wc.MK_LBUTTON if pressed else 0, point)
        return result is None or bool(result)
    except gui.error as exc:
        if not exc.winerror or exc.winerror == 1460:
            raise DesktopError(_UNRESOLVED) from exc
        return False


def _wait_down(click, check):
    """短时等候接收线程实际持有捕获。无权重投，等待中只能让出并释放。"""
    deadline = perf_counter() + .18
    while perf_counter() < deadline:
        d._checkpoint(click)
        check()
        state = click.sample()
        if not click.capture.active() or input_focus.listener(click.hwnd) is not click.tracker:
            raise Takeover("点击等待期间输入归属已变化，已中止。")
        if state == (click.baseline, click.hwnd):
            return
        if state != (click.baseline, 0):
            raise Takeover("点击等待期间检测到其它输入，已中止。")
        d._checkpoint(click, .003)
    raise DesktopError("未核实 Inkscape 实际接收按下，结果待核对，不会重复点击。")


def _release(click, point, check, observed):
    """优先与按下使用同一队列。只有系统明确拒绝入队时，才能另行尝试安全释放。"""
    check()
    try:
        click.releasing = click.capture.before_up()
    except Exception as exc:
        # 归因失败不应跳过抬起。保留未决标记，禁止当作配对成功。
        raise DesktopError(_UNRESOLVED) from exc
    finally:
        if not _post(click.hwnd, False, point):
            check()
            if observed:
                # 已经读到按下才可同步释放，避免抬起越过尚在等待的按下。
                background._message(click.hwnd, wc.WM_LBUTTONUP, 0, point)
            raise DesktopError(_UNRESOLVED)


def _settled(click, check):
    """异常路径在原事件订阅内短暂收尾，系统配对和接收线程读数缺一不可。"""
    try:
        notified = click.capture.ready.wait(.18)
        check()
        released = click.sample(released=True) == (click.baseline, 0)
        return (notified and released and click.capture.active() and click.capture.paired(click.releasing)
                and input_focus.listener(click.hwnd) is click.tracker)
    except (OSError, gui.error, DesktopError):
        return False


def _gesture(click, check, point, publish, key, identity):
    """从按下受理到抬起核实始终持有未决标记。中断后仅清算已经发出的消息。"""
    progress = click.progress(publish)
    _pending[key] = identity
    if not _post(click.hwnd, True, point):
        del _pending[key]
        raise DesktopError("Inkscape 拒绝接收按下，未重复投递。")
    observed = queued_up = False
    try:
        try:
            _wait_down(click, check)
            observed = True
            progress(0, True)
            d._checkpoint(click)
            if not click.held or not click.capture.active():
                raise Takeover("未核实按下的实际归属，已暂停操作。")
        finally:
            _release(click, point, check, observed)
            queued_up = True
            if observed:
                progress(0, False)
        check()
        if input_focus.listener(click.hwnd) is not click.tracker:
            raise Takeover("点击期间的输入监听已变化，请检查结果。")
    except BaseException:
        if queued_up and _settled(click, check):
            del _pending[key]
        raise


def select(snap, hwnd, position, permit, publish, identity, purpose):
    """工具选择必须在原主窗、原接收线程执行，按下后即使取消也只释放一次。"""
    goal = getattr(permit.stop, "visual_goal", None)
    if (purpose != "tool" or not goal or goal.kind != "tool" or goal.result != "selected"
            or hwnd != snap.hwnd or d.foreground_root(hwnd) != hwnd
            or getattr(permit.stop.session, "visual_owner", None) != identity):
        raise DesktopError("这个 Inkscape 窗口仅支持已核实的工具选择。")
    thread, pid = win32process.GetWindowThreadProcessId(hwnd)

    def check():
        """释放不得改投新 HWND、同进程其它线程或复用原句柄的窗口。"""
        if (not thread or pid != snap.pid or not gui.IsWindow(hwnd)
                or tuple(win32process.GetWindowThreadProcessId(hwnd)) != (thread, pid) or owner(snap) != identity):
            raise Takeover("Inkscape 的接收窗口已改变，不能再向它发送消息。")

    check()
    _probe(hwnd)
    point = background._packed(*gui.ScreenToClient(hwnd, position))
    controls.guard(snap, permit, hwnd)
    if controls.recipient(snap, position, permit) != hwnd:
        raise Takeover("工具的接收窗口已改变，未发送点击。")
    key = snap.pid, hwnd
    try:
        with input_focus.directed_click(hwnd, require_pair=True) as click:
            d.begin_input(click.wrap(permit))
            check()
            if (not click.capture or not click.capture.active() or click.capture.thread != thread
                    or click.capture.start is not None or input_focus.listener(hwnd) is not click.tracker
                    or click.sample() != (click.baseline, 0)):
                raise Takeover("无法独立核实工具的输入归属，未发送点击。")
            permit.stop.check(permit.stop.frame)
            d._checkpoint(click)
            _gesture(click, check, point, publish, key, identity)
    except (DesktopError, OSError, gui.error) as exc:
        if key in _pending:
            raise Takeover(_UNRESOLVED) from exc
        raise
    del _pending[key]
