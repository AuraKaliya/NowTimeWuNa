"""在单份原图内换算坐标、生成证据图片并核对笔画边界。"""

from base64 import b64encode
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw


Box = tuple[int, int, int, int]


def center(box):
    """按半开像素区域取中心。"""
    x, y, r, b = box
    return (x+r)//2, (y+b)//2


def mapped(view, raw):
    """0 至 1000 的候选区域只在当次视图内有效。拒绝越界、反向和退化区域。"""
    if type(raw) != list or len(raw) != 4 or any(type(p) != int or not 0 <= p <= 1000 for p in raw):
        raise ValueError("候选区域格式无效")
    l, t, r, b = view
    x, y, u, v = (a + (z-a)*n//1000 for a, z, n in zip((l,t,l,t), (r,b,r,b), raw))
    if u-x < 5 or v-y < 5:
        raise ValueError("目标太小或已越界")
    return x, y, u, v


def neighborhood(size, box, margin=80):
    """保留邻行、标题及端口旁的文字，触边直接截断。"""
    x, y, r, b = box
    return max(0, x-2*margin), max(0, y-margin), min(size[0], r+2*margin), min(size[1], b+margin)


def jpeg(image, region=None, *, mark=None, limit=1440, scale=1, corners=False):
    """仅生成本次授权的传输副本。框线在候选区外，不污染原始像素。"""
    part = image.crop(region) if region else image.copy()
    if mark:
        l, t = (region or (0, 0))[:2]
        x, y, r, b = mark
        draw = ImageDraw.Draw(part)
        if corners:
            # 露出行底板与开关轮廓，避免后加的矩形框与应用选中标志混淆。
            for u, dx in ((x-l-5, 1), (r-l+4, -1)):
                for v, dy in ((y-t-5, 1), (b-t+4, -1)):
                    draw.line([(u+4*dx, v), (u, v), (u, v+4*dy)], fill="#ff31b0", width=2)
        else:
            draw.rectangle((x-l-3, y-t-3, r-l+2, b-t+2), outline="#ff31b0", width=2)
    if scale > 1:
        part = part.resize((part.width * scale, part.height * scale), Image.Resampling.BICUBIC)
    part.thumbnail((limit, limit), Image.Resampling.LANCZOS)
    buf = BytesIO()
    part.save(buf, format="JPEG", quality=92)
    return b64encode(buf.getvalue()).decode("ascii")


def _ink(image, box):
    """估算四周的底色并寻找孤立的前景笔画，拒绝纯底色和密集纹理。"""
    pixels = np.asarray(image.crop(box), dtype=np.int16)
    border = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    base = np.median(border, axis=0).astype(np.int16)
    ink = np.max(np.abs(pixels-base), axis=-1) >= 25
    if ink.sum() < 6 or ink.mean() > .8:
        raise ValueError("无法在原图中分离目标")
    return ink


def _span(occupied):
    """按笔画投影排除一格里并列多个目标。"""
    where = np.flatnonzero(occupied)
    if not where.size or np.diff(where).max(initial=0) > max(4, len(occupied)//4):
        raise ValueError("区域内存在多个可能对象")
    return int(where[0]), int(where[-1])+1


def locate(image, view, raw, role):
    """模型仅提名区域。图标和端口在原图上寻找笔画包围框，禁止任意坐标点击。"""
    box = mapped(view, raw)
    l, t, r, b = box
    w, h = r-l, b-t
    if role == "list":
        if min(w, h) < 42 or w*h > image.width*image.height*.55:
            raise ValueError("列表边界不明确")
        _ink(image, box)
        return box
    icon = role in ("tool", "layer", "port", "toggle")
    bound = 64 if role == "port" else 144
    if h > bound or w > (bound if icon else 460) or icon and not .38 <= w/h <= 2.6:
        raise ValueError("候选过大或跨越多个对象")
    if role == "port":
        from nowtime.adapters.vision import ports
        contour = ports.refine(image, box)
        if contour != box:
            return contour
    ink = _ink(image, box)
    top, bottom = _span(ink.any(axis=1))
    if not icon:
        # 菜单文字可能包含空格。只接受单行，不能按整块菜单或空白位置提交。
        if not ink[:, w//5: w-w//5].any():
            raise ValueError("中心附近没有可辨识的入口")
        return l, t+top, r, t+bottom
    left, right = _span(ink.any(axis=0))
    if (min(right-left, bottom-top) < 4 or abs(left+right-w) > w*.55
            or abs(top+bottom-h) > h*.55):
        raise ValueError("目标偏离中心或不清晰")
    if role == "port" and not .65 <= (right-left)/(bottom-top) <= 1.5:
        raise ValueError("端口轮廓不清晰")
    return l+left, t+top, l+right, t+bottom
