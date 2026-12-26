"""在已授权的本机客户区位图中定位实心图形。不采集窗口，也不发送任何输入。"""

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageChops, ImageDraw

_COLORS = "红橙黄绿青蓝紫粉"
_HUES = np.searchsorted([15, 45, 75, 165, 195, 255, 295, 345], np.arange(256) * 360 / 255)
_HUES = (_HUES % len(_COLORS) + 1).astype(np.uint8)
_MAX_PIXELS = 16_000_000
_MIN_SIZE = 24
_Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Shape:
    """坐标仅在本帧内有效。右下边界不含，中心经验证位于色块内部。"""

    color: str
    kind: str
    box: _Box
    center: tuple[int, int]

    @property
    def label(self) -> str:
        """提供给本地授权与规划共用的图形名称。"""
        return f"{self.color}色{self.kind}"


def _components(labels):
    """按行扫描同色段，合并上下相邻行中实际相交的段，两个同色目标不按颜色合并。"""
    edges = np.diff(labels, axis=1, prepend=np.uint8(0), append=np.uint8(0))
    if np.count_nonzero(edges) > 160_000:
        raise ValueError("画面色块过于复杂，无法可靠区分目标。")
    ys, xs = np.nonzero(edges)
    parents, segments = [], []

    def root(i):
        """压缩相交分支的路径，避免对大量细线重复遍历。"""
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    row = -2
    current = []
    for j in range(len(ys)-1):
        y, left, right = int(ys[j]), int(xs[j]), int(xs[j+1])
        if y != ys[j+1] or not (color := labels[y, left]):
            continue
        if y != row:
            previous, current = (current if y == row+1 else []), []
            row, first = y, 0
        while first < len(previous) and previous[first][1] <= left:
            first += 1
        index = len(parents)
        parents.append(index)
        segments.append((y, left, right))
        current.append((left, right, color, index))
        k = first
        while k < len(previous) and previous[k][0] < right:
            if previous[k][2] == color:
                parents[root(index)] = root(previous[k][3])
            k += 1
    groups = {}
    for i, segment in enumerate(segments):
        groups.setdefault(root(i), []).append(segment)
    return groups.values()


def _triangle(left, right, width, height, area):
    """由轮廓外点拟合三个顶点，再核对实际填充范围，排除同面积的菱形及十字。"""
    yy = np.arange(height)
    points = np.column_stack((np.r_[left, right-1], np.tile(yy, 2)))

    def farthest(point):
        """三角形内离固定点最远的点是顶点之一。"""
        return points[np.argmax(((points - point) ** 2).sum(axis=1))]

    a = farthest((width//2, height//2))
    b = farthest(a)
    x, y = (points-a).T
    dx, dy = b-a
    c = points[np.argmax(np.abs(x*dy - y*dx))]
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).polygon([tuple(map(int, p)) for p in (a, b, c)], fill=1)
    expected = np.asarray(mask)
    if abs(int(expected.sum()) - area) > area * .08:
        return False
    inside = sum(np.count_nonzero(line[l:r]) for line, l, r in zip(expected, left, right, strict=True))
    return inside >= .94 * max(area, int(expected.sum()))


def _classify(image, labels, runs):
    """检查凸性、几何轮廓、内部实色和中心，拒绝裁断、空心、渐变以及细小装饰。"""
    if len(runs) < _MIN_SIZE:
        return None
    top, bottom = runs[0][0], runs[-1][0]+1
    height = bottom-top
    if height < _MIN_SIZE or len(runs) > height*2:
        return None
    if len(runs) != height:
        # 抗锯齿边缘偶有像素跨过色相分界。只接回实际颜色相近的单像素缺口。
        merged = []
        for y, l, r in runs:
            if merged and merged[-1][0] == y:
                _, start, end = merged[-1]
                if l != end+1:
                    return None
                gap = image.getpixel((end, y))
                if not any(all(abs(a-b) <= 16 for a, b in zip(gap, image.getpixel((x, y)), strict=True))
                           for x in (end-1, l)):
                    return None
                merged[-1] = (y, start, r)
            else:
                merged.append((y, l, r))
        runs = merged
    _, left, right = np.asarray(runs).T
    x0, x1 = int(left.min()), int(right.max())
    width = x1-x0
    if (width < _MIN_SIZE or not x0 or not top or x1 == image.width or bottom == image.height
            or max(width, height) > min(width, height) * 6):
        return None
    span = right-left
    area = int(span.sum())
    fill = area / (width*height)
    compact = abs(width-height) <= .06 * max(width, height)
    center = ((x0+x1)//2, (top+bottom)//2)
    if fill >= .97:
        kind = "正方形" if compact else "矩形"
    elif compact and .73 <= fill <= .83:
        dy = (np.arange(height)+.5) / height * 2-1
        radius = width/2 * np.sqrt(1-dy*dy)
        middle = (x0+x1)/2
        error = np.abs(left-(middle-radius)) + np.abs(right-(middle+radius))
        if error.sum() > .06*area:
            return None
        kind = "圆形"
    elif .44 <= fill <= .56 and _triangle(left-x0, right-x0, width, height, area):
        kind = "三角形"
        center = (int(np.average((left+right)/2, weights=span)),
                  int(np.average(np.arange(top, bottom)+.5, weights=span)))
    else:
        return None

    # 去掉混色边缘后，检查内部的色彩一致性，避免整张同色相照片被当成一个按钮。
    box = (x0, top, x1, bottom)
    pixels = np.asarray(image.crop(box))
    rows = np.flatnonzero(span >= max(10, width*.25))
    rows = rows[(rows >= 2) & (rows < height-2)]
    if not rows.size:
        return None
    columns = (left[rows, None]-x0 + span[rows, None]*np.linspace(.2, .8, 9)).astype(int)
    sample = pixels[rows[:, None], columns]
    if np.ptp(sample, axis=(0, 1)).max() > 22:
        return None
    x, y = center
    color = int(labels[top, left[0]])
    if not np.all(labels[y-2:y+3, x-2:x+3] == color):
        return None
    return Shape(_COLORS[color-1], kind, box, center)


def _labels(image):
    """识别与擦除共用同一套实色分类条件，零值表示非候选像素。"""
    hue, saturation, value = image.convert("HSV").split()
    labels = _HUES[np.asarray(hue)]
    labels[(np.asarray(saturation) < 108) | (np.asarray(value) < 90)] = 0
    return labels


def detect(image: Image.Image) -> tuple[Shape, ...]:
    """仅返回当前原始 RGB 帧中可定位的图形。场景过载时拒绝截断，以免制造假唯一。"""
    if image.mode != "RGB" or not 0 < image.width * image.height <= _MAX_PIXELS:
        raise ValueError("需要尺寸有效的 RGB 客户区图像。")
    labels = _labels(image)
    return tuple(item for runs in _components(labels) if (item := _classify(image, labels, runs)))


def unique(found, color: str, kind: str) -> Shape:
    """仅供目标名精确且唯一时使用。无法确定时交还用户，不按顺序猜测。"""
    matches = [item for item in found if item.color == color and item.kind == kind]
    if len(matches) != 1:
        raise ValueError("目标不存在或存在多个同名图形，请明确指定。")
    return matches[0]


def is_blank(image: Image.Image, box: _Box) -> bool:
    """验证候选落点在客户区内且全部像素一致。调用方还需与原画布背景比对。"""
    l, t, r, b = box
    if image.mode != "RGB" or not (0 <= l < r <= image.width and 0 <= t < b <= image.height):
        return False
    return all(low == high for low, high in image.crop(box).getextrema())


def _sides(box, gap, width):
    """将外接矩形与原图形间的选框拆为四条互不重叠的矩形边。"""
    l, t, r, b = box
    l, t, r, b = l-gap, t-gap, r+gap, b+gap
    return ((l, t, r, t+width), (l, b-width, r, b),
            (l, t+width, l+width, b-width), (r-width, t+width, r, b-width))


def _outline(image, target):
    """定位与内外底色形成对比的整圈黑白选框。单边、局部闪烁或仅目标变色均不算。"""
    l, t, r, b = target.box
    limit = min(16, l, t, image.width-r, image.height-b)
    if image.mode != "RGB" or limit < 3:
        return ()
    x, y = target.center
    # 先沿四条射线寻找等宽、同色的候选，再逐边检查完整像素。
    rays = [(image.getpixel((x, t-i)), image.getpixel((x, b+i-1)),
             image.getpixel((l-i, y)), image.getpixel((r+i-1, y))) for i in range(1, limit+1)]
    for start in range(1, limit-1):
        ink = rays[start][0]
        if max(ink)-min(ink) > 20 or 60 < ink[0] < 195:
            continue
        end = start
        while end < limit and all(pixel == ink for pixel in rays[end]):
            end += 1
        if end == limit or not 1 <= end-start <= 6:
            continue
        if any(abs(pixel[0]-ink[0]) < 50 for pixel in rays[start-1]+rays[end]):
            continue
        edges = _sides(target.box, end, end-start)
        if all(image.crop(edge).getcolors(1) == [((edge[2]-edge[0])*(edge[3]-edge[1]), ink)]
               for edge in edges):
            return edges
    return ()


def has_outline(image: Image.Image, target: Shape) -> bool:
    """检查当前候选是否已有完整对比选框。"""
    return bool(_outline(image, target))


def erase(image: Image.Image, target: Shape) -> Image.Image:
    """仅在副本上去掉已识别的同色连通域及其完整选框，保留图形角落、间隙和相邻像素。"""
    l, t, r, b = target.box
    if not (11 <= l < r <= image.width-11 and 11 <= t < b <= image.height-11):
        raise ValueError("无法确认图形附近的底色。")
    result = image.copy()
    background = image.getpixel((l-11, t-11))
    x, y = target.center
    labels = _labels(image.crop(target.box))
    if labels[y-t, x-l] != _COLORS.index(target.color)+1:
        raise ValueError("图形中心的颜色已改变。")
    for part in _components(labels):
        if any(row == y-t and left <= x-l < right for row, left, right in part):
            for row, left, right in part:
                result.paste(background, (l+left, t+row, l+right, t+row+1))
            break
    for edge in _outline(image, target):
        result.paste(background, edge)
    return result


def _blank_ring(image, edges):
    """无选框帧中，原框位置与外侧紧邻的底色必须一致，防止把重绘误判为取消选中。"""
    left, top, right, _ = edges[0]
    bottom = edges[1][3]
    ink = image.getpixel((left-1, top-1))
    outer = _sides((left, top, right, bottom), 1, 1)
    return all(image.getpixel(edge[:2]) == ink and is_blank(image, edge) for edge in (*edges, *outer))


def unchanged_or_deselected(before: Image.Image, after: Image.Image) -> bool:
    """比较已剔除本次目标变化的两帧，唯独允许一处原有选框恢复底色。"""
    if before.size != after.size or before.mode != "RGB" or after.mode != "RGB":
        return False
    delta = ImageChops.difference(before, after)
    if delta.getbbox() is None:
        return True
    for other in detect(before):
        if not (old := _outline(before, other)) or _outline(after, other):
            continue
        if not _blank_ring(after, old):
            return False
        for edge in old:
            delta.paste(0, edge)
        return delta.getbbox() is None
    return False


def selected(before: Image.Image, after: Image.Image, target: Shape) -> bool:
    """只接受新目标出现选框，可同时清除一处旧框。所有其他画面像素必须一致。"""
    if before.size != after.size or before.mode != "RGB" or after.mode != "RGB":
        return False
    new = _outline(after, target)
    if not new or _outline(before, target) or not _blank_ring(before, new):
        return False
    if target not in detect(before):
        return False
    restored = after.copy()
    for edge in new:
        restored.paste(before.crop(edge), edge)
    return unchanged_or_deselected(before, restored)
