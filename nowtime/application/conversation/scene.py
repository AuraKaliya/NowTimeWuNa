"""从获准的固定窗口帧提取局部证据。仅读取已有采样，不持有输入权限或跨请求缓存。"""

import base64
import re
from io import BytesIO

from PIL import Image, ImageChops

from nowtime.core.observation import Snapshot


_COMPARE = re.compile(r"刚才|刚刚|变化|前后|之前|刚发生|上一次|对比|消失|不见|多了|变了|变成|少了|"
                      r"前一[步帧]|earlier|before|chang(?:e|ed)", re.I)
_REFERENCE = re.compile(r"这个|那个|这里|那里|那一|这一|它|上面说的|再看")
_HORIZONTAL = re.compile(r"(左|右)(?=[上中下边侧方角]|(?:下|上)?的)")
_VERTICAL = re.compile(r"(上|下)(?=[方边侧角部]|面的)|(?:左|右)(上|下)")
_MIDDLE = re.compile(r"中间|中央|中心")


def comparing(question):
    """只在问题确实要求比较时提供前一变化帧。"""
    return bool(_COMPARE.search(question))


def _window(frame):
    """确认原尺寸附图、共享缩图和快照仍属于同一次授权采样。"""
    detail = getattr(frame, "detail", None)
    if not detail or not frame.image or type(frame.snapshot) is not Snapshot:
        return False
    s, bound = frame.snapshot, detail.source
    return (s.hwnd == bound.hwnd and s.pid == bound.pid and s.title == bound.title == frame.title
            and frame.created == s.created == bound.created and frame.rect == s.rect == bound.rect
            and frame.image == s.image == bound.image)


def _size(frame):
    """所有裁切均以客户区物理像素为基准，允许负屏幕坐标。"""
    x, y, r, b = frame.rect
    return r - x, b - y


def _position(words, frame):
    """优先在当前帧重新找具名目标。重名、复数方位和明显冲突不按第一项猜。"""
    width, height = _size(frame)
    xs = set(_HORIZONTAL.findall(words))
    ys = {a or b for a, b in _VERTICAL.findall(words)}
    if len(xs) > 1 or len(ys) > 1:
        return None, "涉及多个方向，请结合整幅画面辨认。"
    x = 0 if "左" in xs else width if "右" in xs else None
    y = 0 if "上" in ys else height if "下" in ys else None
    targets = [c for c in frame.snapshot.controls if len(c.name) >= 2 and c.name.casefold() in words.casefold()]
    # 同一名称包含较短的名称时只匹配较完整的一项。
    targets = [c for c in targets if not any(c.name != d.name and c.name in d.name for d in targets)]
    if not targets and re.search(r"选中的|当前选中", words):
        targets = [c for c in frame.snapshot.controls if c.selected is True]
    if targets:
        ox, oy = frame.rect[:2]
        centers = [(c.center[0] - ox, c.center[1] - oy) for c in targets]
        centers = [(a, b) for a, b in centers if 0 <= a < width and 0 <= b < height
                   and (x is None or abs(x - a) < width / 2)
                   and (y is None or abs(y - b) < height / 2)]
        if len(centers) != 1:
            return None, "名称或位置未能唯一对应，请保留歧义。"
        return centers[0], "当前匹配控件附近"
    if x is not None or y is not None or _MIDDLE.search(words):
        return (width // 2 if x is None else x, height // 2 if y is None else y), "所述方位附近"
    return None, ""


def _change(previous, current):
    """在概览中寻找紧凑的差异区域。大范围重绘用全图比对，不强行取中心。"""
    with (Image.open(BytesIO(base64.b64decode(previous.image)), formats=["JPEG"]) as a,
          Image.open(BytesIO(base64.b64decode(current.image)), formats=["JPEG"]) as b):
        if a.size != b.size:
            return None
        rgb = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).split()
        mask = ImageChops.lighter(ImageChops.lighter(*rgb[:2]), rgb[2]).point(lambda n: 255 if n >= 40 else 0)
        bounds = mask.getbbox()
        if not bounds or mask.histogram()[255] < 8:
            return None
        x, y, r, bot = bounds
        width, height = _size(current)
        if (r - x) * width > 416 * a.width or (bot - y) * height > 384 * a.height:
            return None
        return round((x + r) * width / (2 * a.width)), round((y + bot) * height / (2 * a.height))


def _crop(frame, box):
    """仅从本次采样的原尺寸 JPEG 取图。没有原图时不放大共享缩图冒充细节。"""
    data = frame.detail.jpeg or base64.b64decode(frame.image)
    with Image.open(BytesIO(data), formats=["JPEG"]) as raw:
        if raw.size != _size(frame):
            return None
        return raw.crop(box).convert("RGB")


def _detail(frame, previous, question, dialogue):
    """生成单个局部或同一客户区位置的前后对照。模型仍会收到最新完整画面。"""
    if not _window(frame):
        return "", None
    if previous and (not _window(previous) or _size(previous) != _size(frame)):
        return "窗口尺寸或原始取景条件有变化，请按整体布局对比。", None
    center, reason = _position(question, frame)
    if not center and not reason and _REFERENCE.search(question) and not previous:
        # 只借上轮用户提及的位置或名称，不能从模型回答或旧图带入坐标。
        for line in reversed(dialogue[-10:]):
            words = line.get("content")
            if line.get("role") == "user" and isinstance(words, str) and words != question:
                center, reason = _position(words[:800], frame)
                if center:
                    reason = "根据上轮提问在当前画面重新寻找的候选区域，指代不明确时请确认"
                break
    if not center and previous and not reason:
        center = _change(previous, frame)
        if center:
            reason = "局部像素差异附近"
    if not center:
        return reason, None

    width, height = _size(frame)
    w, h = min(width, 512 if previous else 704), min(height, 480)
    if (w, h) == (width, height):
        return "", None
    x = max(0, min(width - w, center[0] - w // 2))
    y = max(0, min(height - h, center[1] - h // 2))
    box = x, y, x + w, y + h
    current = _crop(frame, box)
    if current is None:
        return "仅有全局缩图，细节看不清时请说明。", None
    note = (f"{reason}。范围为全图从左到右 {x / width:.0%} 到 {(x+w) / width:.0%}，"
            f"从上到下 {y / height:.0%} 到 {(y+h) / height:.0%}。")
    if previous:
        old = _crop(previous, box)
        if old is None:
            return "", None
        picture = Image.new("RGB", (w * 2 + 8, h), (120, 120, 120))
        picture.paste(old)
        picture.paste(current, (w + 8, 0))
        age = round((frame.created - previous.created) * 1000)
        note += f"左图为 {age} 毫秒前，右图为当前同一区域。位置相同不保证对象相同。"
    else:
        picture = current
        note += "当前帧局部，仅辅助阅读。"
    data = BytesIO()
    picture.save(data, "JPEG", quality=91)
    return note, base64.b64encode(data.getvalue()).decode("ascii")


def supplement(frame, previous, question, dialogue):
    """附图失败不影响原来的授权缩图。既不重取旧画面，也不回退到其它来源。"""
    if comparing(question) and not previous:
        return "没有可比较的同源变化画面。只说明可观察的现状，不能断定之前发生的事。", None
    try:
        return _detail(frame, previous, question, dialogue)
    except (OSError, ValueError):
        return "局部细节不可用，请仅依据完整画面回答。", None
