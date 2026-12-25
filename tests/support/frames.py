"""合成观察帧与压缩图像。"""

import base64
import time
from io import BytesIO
from PIL import Image
from nowtime.adapters.windows import foreground as desktop, watch


def jpeg(color):
    data = BytesIO()
    Image.new("RGB", (780, 500), color).save(data, "JPEG")
    return base64.b64encode(data.getvalue()).decode("ascii")


def frame(version, label, *, changed=True, pid=1, title="示例", image=None, monitor=False):
    box = (0, 0, 780, 500)
    control = desktop.Control(50000, "按钮", label, (1, 1, 7, 9), (1,), True, False)
    created = time.monotonic() - (10 - version)
    snap = desktop.Snapshot(22, title, pid, box, (control,), image, created)
    return watch.Frame(
        version=version,
        title=title,
        text=snap.text,
        snapshot=None if monitor else snap,
        changed=changed,
        created=created,
        image=image,
        rect=box,
    )
