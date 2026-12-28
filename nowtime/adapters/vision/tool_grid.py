"""在本帧像素里提名成排图标。编号没有操作权限，不缓存或跨帧复用。"""

from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from nowtime.adapters.vision import shapes, visual_geometry as pixels


_LIMIT = 80


def _edges(image):
    """任一通道的局部对比即可形成边缘。连接相距几像素的笔画并保留按钮间的空隙。"""
    mask = np.zeros((image.height, image.width), dtype=bool)
    for channel in np.asarray(image).transpose(2, 0, 1):
        values = channel.astype(np.int16)
        mask[1:, :] |= np.abs(np.diff(values, axis=0)) >= 32
        mask[:, 1:] |= np.abs(np.diff(values, axis=1)) >= 32
    # 只膨胀一像素，防止把相距四像素的选中底板、栏线和图标并为一块。
    mask[1:] |= mask[:-1]
    mask[:-1] |= mask[1:]
    mask[:, 1:] |= mask[:, :-1]
    mask[:, :-1] |= mask[:, 1:]
    return mask.view(np.uint8)


def _strokes(image, view):
    """按图标附近的实际底色和局部对比度排除压缩产生的弱色边。"""
    patch = np.asarray(image.crop(view), dtype=np.int16)
    border = np.concatenate([patch[0], patch[-1], patch[:, 0], patch[:, -1]])
    contrast = np.abs(patch-np.median(border, axis=0)).max(axis=2)
    return contrast >= max(25, .38*contrast.max())


def isolated(image: Image.Image, *, max_aspect=1.65, strict=False) -> list[pixels.Box]:
    """按连通边缘、笔画和留白筛选图标。供本机按列查找时保留完整候选，过载时放弃整帧。"""
    if image.mode != "RGB" or not 0 < image.width * image.height <= 16_000_000:
        raise ValueError("需要尺寸有效的 RGB 客户区图像。")
    try:
        groups = shapes._components(_edges(image))
    except ValueError:
        # 沿用本机色块检测的复杂度上限。密集纹理不做截断猜测。
        if strict:
            raise ValueError("图标检测超出本次范围，请缩小观察区域。") from None
        return []
    boxes = set()
    for runs in groups:
        top, bottom = runs[0][0], runs[-1][0]+1
        if not 10 <= bottom-top <= 140:
            continue
        left = min(start for _, start, _ in runs)
        right = max(end for _, _, end in runs)
        if not 10 <= right-left <= 140 or not .5 <= (right-left)/(bottom-top) <= max(2, max_aspect):
            continue
        # 带描边的高亮底板会与笔画相连。向内另取一圈，只有四周留白时才保留内框。
        side = min(right-left, bottom-top)
        for inset in ((-1, round(side*.14)) if side >= 20 else (-1,)):
            x, y, u, v = left+inset, top+inset, right-inset, bottom-inset
            if x < 0 or y < 0 or u > image.width or v > image.height:
                continue
            try:
                box = pixels.locate(image, (x, y, u, v), [0, 0, 1000, 1000], "tool")
            except ValueError:
                continue
            if inset > 0:
                # 局部底色与外层面板差别大时，JPEG 色边可能超过初筛的固定对比度。
                rows, cols = np.nonzero(_strokes(image, (x, y, u, v)))
                if not rows.size:
                    continue
                box = x+int(cols.min()), y+int(rows.min()), x+int(cols.max())+1, y+int(rows.max())+1
            l, t, r, b = box
            if l <= x or t <= y or r >= u or b >= v:
                continue
            w, h = r-l, b-t
            if min(w, h) >= 7 and w*h >= 56 and .60 <= w/h <= max_aspect:
                boxes.add(box)
        if len(boxes) > 1024:
            if strict:
                raise ValueError("图标检测超出本次范围，请缩小观察区域。")
            return []
    return sorted(boxes, key=lambda b: (b[1], b[0], b[3], b[2]))


def ranked(image, *, strict=False):
    """给同排或同列、尺寸接近的图标排序。保留全部候选供本帧按区域分页。"""
    boxes = isolated(image, strict=strict)
    if len(boxes) < 2:
        return []
    centers = np.array([pixels.center(box) for box in boxes])
    sizes = np.array([max(r-l, b-t) for l, t, r, b in boxes])
    scored = []
    for index, size in enumerate(sizes):
        # 以笔画尺寸衡量间距，横向、纵向均无需预设边栏位置、列数或缩放。
        delta = np.abs(centers - centers[index])
        along, across = delta.max(axis=1), delta.min(axis=1)
        scale = (sizes + size) / 2
        near = ((np.abs(sizes-size) <= .40*scale) & (across <= .23*scale)
                & (along > 1.1*scale) & (along < 3.6*scale))
        if not near.any():
            continue
        axis = np.argmax(delta, axis=1)
        regular = any(np.count_nonzero(near & (axis == axis[i])
                                        & (np.abs(along-along[i]) <= .25*scale)) >= 2
                      for i in np.flatnonzero(near))
        scored.append((regular, int(near.sum()), index))
    # 一圈选中底板和内部笔画可能各有独立边缘。优先使用得到邻居支持的内层，
    # 以免把大图标中央的空洞当成小图标。保留画面顺序，编号仅对本次结果有效。
    ordered = sorted(scored, key=lambda item: (-item[0], -item[1], item[2]))
    supported = [boxes[i] for _, _, i in ordered]
    selected = []
    for _, _, index in ordered:
        l, t, r, b = boxes[index]
        if any(l < x and t < y and r > u and b > v for x, y, u, v in supported):
            continue
        selected.append(boxes[index])
    return selected


def _order(box):
    """同一页从上到下、从左到右编号。"""
    l, t, r, b = box
    return t, l, b, r


def tiles(image: Image.Image) -> list[pixels.Box]:
    """兼容单页只读预览。多页探索使用 pages，不以本页长度推断完整性。"""
    return sorted(ranked(image)[:_LIMIT], key=_order)


@dataclass(frozen=True)
class IconPage:
    """一批原图坐标。页号和图标编号仅相对本轮视野有效，图片按需生成。"""

    choices: tuple[pixels.Box, ...]
    region: pixels.Box
    number: int
    total: int

    def sheet(self, image):
        """从本次原图中按页内次序取图，不屏蔽未知形状。"""
        return sheet(image, self.choices)


def _partition(boxes, limit):
    """沿相邻图标间隔划分区域，优先在栏之间分页，密集矩阵按轴均分。"""
    if len(boxes) <= limit:
        yield tuple(sorted(boxes, key=_order))
        return
    # 只在中间部分寻找断点，避免单个离群图标导致极端递归和大量单项页。
    guard = max(1, len(boxes)//4)
    best = None
    for axis in (1, 0):
        ordered = sorted(boxes, key=lambda b: pixels.center(b)[axis])
        for index in range(guard, len(ordered)-guard+1):
            gap = ordered[index][axis] - ordered[index-1][axis+2]
            rank = gap, -abs(2*index-len(boxes))
            if best is None or rank > best[0]:
                best = rank, ordered, index
    _, ordered, mid = best
    yield from _partition(ordered[:mid], limit)
    yield from _partition(ordered[mid:], limit)


def pages(image, category, *, view=None, page_size=_LIMIT):
    """按指定视野重新检测并映射回原图。熟悉的外观仅影响页序，不删除不匹配项。"""
    if type(page_size) is not int or not 1 <= page_size <= _LIMIT:
        raise ValueError("无效的图标页容量。")
    if view is None:
        view = (0, 0, *image.size)
    if not isinstance(view, tuple) or len(view) != 4 or any(type(n) is not int for n in view):
        raise ValueError("图标视野无效。")
    x, y, u, v = view
    if not (0 <= x < u <= image.width and 0 <= y < v <= image.height):
        raise ValueError("图标视野超出当前帧。")
    part = image if view == (0, 0, *image.size) else image.crop(view)
    boxes = [(l+x, t+y, r+x, b+y) for l, t, r, b in ranked(part, strict=True)]
    if len(boxes) < 4:
        return ()
    groups = list(_partition(boxes, page_size))
    if len(groups) > 1 and category in ("crop", "rectangle"):
        groups.sort(key=lambda group: not any(plausible(image, box, category) for box in group))
    return tuple(IconPage(group, (min(b[0] for b in group), min(b[1] for b in group),
                                  max(b[2] for b in group), max(b[3] for b in group)), n, len(groups))
                 for n, group in enumerate(groups, 1))


def _bars(ink):
    """找上下长横笔画，转置后同样检查左右竖笔画。"""
    height, width = ink.shape
    rows = np.flatnonzero(ink.sum(axis=1) >= width*.56)
    if not rows.size or rows[-1]-rows[0] < height*.42:
        return None
    return int(rows[0]), int(rows[-1])


def _opposite_tips(ink, start, end):
    """向两侧外伸的笔画应分别靠近另一轴的两端，排除圆环与对称井字格。"""
    before = np.nonzero(ink[:start])[1]
    after = np.nonzero(ink[end+1:])[1]
    return bool(before.size and after.size and abs(before.mean()-after.mean()) >= ink.shape[1]*.28)


def plausible(image: Image.Image, box: pixels.Box, category: str) -> bool:
    """仅否决与指定轮廓矛盾的候选。其它工具不做推断，通过也不代表目标唯一。"""
    if category not in ("crop", "rectangle"):
        return True
    l, t, r, b = box
    if not (0 < l < r < image.width and 0 < t < b < image.height
            and 7 <= r-l <= 144 and 7 <= b-t <= 144):
        return False
    # 从图标紧邻的背景采样，选中时沿用当前底板，不依赖主题或前景色。
    ink = _strokes(image, (l-1, t-1, r+1, b+1))[1:-1, 1:-1]
    rows, cols = _bars(ink), _bars(ink.T)
    if not rows or not cols:
        return False
    top, bottom = rows
    left, right = cols
    height, width = ink.shape
    core = ink[height//3:height-height//3, width//3:width-width//3]
    if category == "rectangle":
        # 完整四边应靠近外缘，允许轻微的抗锯齿及角点修饰。
        return bool(core.mean() < .25 and bottom-top >= height*.72 and right-left >= width*.72
                    and ink[[top, bottom]].mean() >= .76 and ink[:, [left, right]].mean() >= .76)
    # 裁切工具的折线交叉后向外延伸。保留可带斜切线的中部，拒绝普通闭合边框。
    vertical = max(top, height-1-bottom)
    horizontal = max(left, width-1-right)
    return bool(bottom-top >= height*.50 and right-left >= width*.50
                and core.mean() < .68 and vertical >= height*.08 and horizontal >= width*.08
                and (_opposite_tips(ink, top, bottom) or _opposite_tips(ink.T, left, right)))


def sheet(image: Image.Image, boxes: list[pixels.Box]) -> str:
    """按给定顺序从 1 编号，编号位于图标上方，不覆盖图标笔画。"""
    if not 0 < len(boxes) <= _LIMIT:
        raise ValueError("需要有限且非空的图标候选。")
    cols = ceil(sqrt(len(boxes)))
    result = Image.new("RGB", (cols*112, ceil(len(boxes)/cols)*128), "#ccd2d9")
    draw = ImageDraw.Draw(result)
    font = ImageFont.load_default(size=23)
    for index, (l, t, r, b) in enumerate(boxes):
        if not (0 <= l < r <= image.width and 0 <= t < b <= image.height):
            raise ValueError("候选图标超出本次视图。")
        x, y = index % cols*112, index // cols*128
        draw.rectangle((x+2, y+2, x+109, y+125), fill="white")
        draw.text((x+56, y+17), str(index+1), anchor="mm", fill="#102743", font=font)
        patch = image.crop((max(0, l-2), max(0, t-2), min(image.width, r+2), min(image.height, b+2)))
        scale = 86/max(patch.size)
        size = tuple(max(1, round(n*scale)) for n in patch.size)
        result.paste(patch.resize(size, Image.Resampling.BICUBIC), (x+56-size[0]//2, y+79-size[1]//2))
    return pixels.jpeg(result)
