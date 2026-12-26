"""在局部原图上核对彩色端口的轮廓，不推断端口方向、连接状态或输入许可。"""

import numpy as np
from PIL import Image

from nowtime.adapters.vision import shapes


def _disk(data, contour):
    """端口中心应为近似同色的实心圆。边缘允许抗锯齿，不允许内孔、方角或细长轮廓。"""
    h, w = data.shape[:2]
    if min(w, h) < 6 or max(w, h) > 42 or abs(w-h) > max(1, .13*max(w, h)):
        return False
    yy, xx = np.ogrid[:h, :w]
    distance = ((2*xx+1-w)/w)**2 + ((2*yy+1-h)/h)**2
    solid = np.max(np.abs(data-data[h//2, w//2]), axis=2) < 30
    # 半透明的外缘仍计入形状；只有中心和方角处用实际色值判断是否实心、是否越界。
    return (solid[distance < .50].all() and not solid[distance > 1.12].any()
            and contour[distance < .50].all() and np.mean(contour != (distance <= 1)) <= .16)


def refine(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """只细化原提名内唯一、靠近中心的彩色插口。无法确认时原样交回原有判据。"""
    l, t, r, b = box
    w, h = r-l, b-t
    if (image.mode != "RGB" or not (0 <= l < r <= image.width and 0 <= t < b <= image.height)
            or min(w, h) < 5 or max(w, h) > 64 or not .38 <= w/h <= 2.6):
        return box
    # 节点内外可能恰好是不同的底色。用通道间的色差分离彩点，不从整块灰阶背景推测前景。
    # 最多补两像素裁边，第三像素用于核实轮廓没有向外延伸。
    x, y = max(0, l-3), max(0, t-3)
    view = (x, y, min(image.width, r+3), min(image.height, b+3))
    pixels = np.asarray(image.crop(view), dtype=np.int16)
    chroma = np.ptp(pixels, axis=2)
    candidates = []
    for runs in shapes._components((chroma >= 45).astype(np.uint8)):
        top, bottom = runs[0][0], runs[-1][0]+1
        left, right = min(a for _, a, _ in runs), max(z for _, _, z in runs)
        if min(bottom-top, right-left) < 6:
            continue
        if not left or not top or right == pixels.shape[1] or bottom == pixels.shape[0]:
            return box
        # 按当前色块自身的色度去除半透明外缘，不能以某种指定颜色作为连接依据。
        patch = chroma[top:bottom, left:right]
        threshold = max(45, .5*patch.max())
        rows, cols = np.nonzero(patch >= threshold)
        a, z = left+int(cols.min()), left+int(cols.max())+1
        c, d = top+int(rows.min()), top+int(rows.max())+1
        if not _disk(pixels[c:d, a:z], chroma[c:d, a:z] >= threshold):
            return box
        candidates.append((x+a, y+c, x+z, y+d))
    if len(candidates) != 1:
        return box
    a, c, z, d = candidates[0]
    # 沿用端口提名的中心容差，即使框很大也不能沿着节点边界搜索远处的插口。
    if (abs(a+z-l-r) > min(20, .55*w+1) or abs(c+d-t-b) > min(20, .55*h+1)
            or min(z-a, d-c) < .25*min(w, h)):
        return box
    return candidates[0]


def pair(image):
    """只提名同高、同色、相隔足够远且唯一的一对小型圆点。连线许可仍须检查整条路径。"""
    if image.width * image.height > 10_000_000:
        return None
    rgb = np.asarray(image)
    spots = []
    for runs in shapes._components((np.ptp(rgb, axis=2) >= 45).astype(np.uint8)):
        l, r = min(a for _, a, _ in runs), max(z for _, _, z in runs)
        t, b = runs[0][0], runs[-1][0]+1
        if not 6 <= r-l <= 42 or abs((b-t)-(r-l)) > 2:
            continue
        roi = l-3, t-3, r+3, b+3
        hit = refine(image, roi)
        if hit != roi:
            spots.append(hit)
        if len(spots) > 64:
            return None
    pairs = []
    for left in spots:
        l, t, r, b = left
        for right in spots:
            a, y, u, v = right
            if a-r < max(36, 4*(r-l)) or abs((b+t)-(y+v)) > b-t or abs((u-a)-(r-l)) > 2:
                continue
            color = rgb[(t+b)//2, (l+r)//2].astype(np.int16)
            if np.max(np.abs(color-rgb[(y+v)//2, (a+u)//2])) <= 25:
                pairs.append((left, right))
    return pairs[0] if len(pairs) == 1 else None
