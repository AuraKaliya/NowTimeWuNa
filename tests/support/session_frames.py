"""构造固定控件的会话帧。"""

from time import monotonic
from nowtime.adapters.windows import foreground as desktop, watch


SRC = watch.Source(5, "fixture", 22)
RECT = (0, 0, 800, 300)
NODE = desktop.Control(50002, "复选框", "自动换行", (4, 7, 20, 30), (5,), True, False, False)


def frame(v, changed=True):
    now = monotonic()
    snap = desktop.Snapshot(SRC.hwnd, SRC.title, SRC.pid, RECT, (NODE,), None, now)
    return watch.Frame(v, now, changed, None, snap.text, snap, RECT, SRC.title)
