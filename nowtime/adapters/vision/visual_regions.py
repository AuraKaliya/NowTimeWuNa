"""纯像素候选与证据。所有局部坐标始终相对于同一份客户区原图。"""

from base64 import b64encode
from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image, ImageChops, ImageDraw

from nowtime.adapters.vision import visual_rows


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


def _crop_strokes(image, box):
    """交叉点之外的笔画应伸向相对的两角，不能仅凭四条长线认定裁切。"""
    l, t, r, b = box
    try:
        ink = _ink(image, (l-1, t-1, r+1, b+1))[1:-1, 1:-1]
    except ValueError:
        return False
    h, w = ink.shape
    return (ink[0, :w//2].any() and ink[-1, w//2:].any()
            and ink[:h//2, 0].any() and ink[h//2:, -1].any()
            and not ink[:max(1, h*2//25), w*3//4:].any()
            and not ink[-max(1, h*2//25):, :w//4].any())


def compatible_icon(image, box, category):
    """识别熟悉的轮廓，返回假只代表没有这种正向旁证。"""
    from nowtime.adapters.vision import tool_grid
    return tool_grid.plausible(image, box, category) and (category != "crop" or _crop_strokes(image, box))


def unsafe_icon(image, box):
    """通用写入否决。拒绝低对比度、失去轮廓和紧凑交叉的关闭符号。"""
    l, t, r, b = box
    if image.mode != "RGB" or not (0 < l < r < image.width and 0 < t < b < image.height):
        return True
    if not 7 <= min(r-l, b-t) <= max(r-l, b-t) <= 144:
        return True
    try:
        ink = _ink(image, (l-1, t-1, r+1, b+1))[1:-1, 1:-1]
    except ValueError:
        return True
    if np.ptp(np.asarray(image.crop(box), dtype=np.int16), axis=(0, 1)).max() < 40:
        return True
    # 叉号在两个对角线带内均有连续笔画且几乎没有其余内容。
    h, w = ink.shape
    yy, xx = np.ogrid[:h, :w]
    x, y = (xx+.5)/w, (yy+.5)/h
    tolerance = min(.24, max(.12, 2/min(h, w)))
    main, reverse = abs(x-y) <= tolerance, abs(x+y-1) <= tolerance
    return bool((ink & main).any(axis=1).mean() >= .85
                and (ink & reverse).any(axis=1).mean() >= .85
                and (ink & ~(main | reverse)).sum() < .11*ink.sum())


def icon_pages(image, category, *, view=None, page_size=80):
    """保留视野内的全部已提名组。页面容量与采集覆盖分离。"""
    from nowtime.adapters.vision import tool_grid
    return tool_grid.pages(image, category, view=view, page_size=page_size)


def icon_at(choices, index):
    """编号只在配套图表中有效，不接受空位、布尔值、越界或已否决项。"""
    if type(index) is not int or not 1 <= index <= len(choices) or not choices[index-1]:
        raise ValueError("未识别到匹配的工具图标")
    return choices[index-1]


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


def _difference(before, after):
    """按颜色通道比较未压缩位图，单独忽略轻微色阶波动。"""
    diff = ImageChops.difference(before, after)
    return np.asarray(diff).max(axis=2) >= 18


def _patch(mask, box):
    """按原图区域截取变化掩码。"""
    l, t, r, b = box
    return mask[t:b, l:r]


def _linked(mask, start, end):
    """验证两个端点之间存在相连的新像素路径，排除只有焦点框或两端变化。"""
    x, y = center(start)
    u, v = center(end)
    if max(abs(x-u), abs(y-v)) < 36 or mask.sum() > 120000:
        return False
    a, b = (max(9, (r-l)//2+5) for l, _, r, _ in (start, end))
    rows, cols = np.nonzero(mask)
    pending = [(int(i), int(j)) for i,j in zip(rows, cols) if max(abs(j-x), abs(i-y)) <= a]
    seen = set(pending)
    while pending:
        i, j = pending.pop()
        if max(abs(j-u), abs(i-v)) <= b:
            return True
        for m in range(max(i-1, 0), min(i+2, mask.shape[0])):
            for n in range(max(j-1, 0), min(j+2, mask.shape[1])):
                if mask[m,n] and (m,n) not in seen:
                    seen.add((m,n))
                    pending.append((m,n))
    return False


def _plate(image, box):
    """图标紧邻的一周应为同一块底色，排除轮廓被裁断、遮挡和邻项侵入。"""
    l, t, r, b = box
    if image.mode != "RGB" or not (0 < l < r < image.width and 0 < t < b < image.height):
        return None
    patch = np.asarray(image.crop((l-1, t-1, r+1, b+1)), dtype=np.int16)
    rim = np.concatenate((patch[0], patch[-1], patch[:, 0], patch[:, -1]))
    inside = np.median(rim, axis=0)
    return inside if (np.max(abs(rim-inside), axis=1) < 20).mean() >= .95 else None


def highlighted(image, box):
    """水平、垂直两个方向都要在图标附近找到成对底板边界，单根栏线不能作证。"""
    inside = _plate(image, box)
    if inside is None:
        return False
    l, t, r, b = box
    for axis in (0, 1):
        size = (b-t, r-l)[axis]
        a, z = (t, b) if not axis else (l, r)
        lo, hi = max(0, a-size), min(image.size[1-axis], z+size)
        if not (a-lo >= 3 and hi-z >= 3):
            return False
        strip = np.asarray(image.crop((l,lo,r,hi) if not axis else (lo,t,hi,b)), dtype=np.int16)
        colors = np.median(strip, axis=1-axis)
        # 检查边界之外有连续的面板底色。若紧贴边框后立刻回到内部色，只是轮廓提示。
        for step in range(3, min(a-lo, hi-z)):
            outside = colors[[a-lo-step, a-lo-step-1, z-lo+step-1, z-lo+step]]
            if np.ptp(outside, axis=0).max() < 20 and np.max(abs(outside[0]-inside)) >= 24:
                far = np.concatenate((colors[max(0,a-lo-step-6):a-lo-step+1],
                                      colors[z-lo+step-1:z-lo+step+6]))
                if (np.max(abs(far-inside), axis=1) < 20).mean() < .5:
                    break
        else:
            return False
    return True


def _activated(before, after, box):
    """要求从无选中底板到有底板，拒绝图标消失、换图和单纯重绘。"""
    old, new = _plate(before, box), _plate(after, box)
    if old is None or new is None or np.max(abs(old-new)) < 24:
        return False
    if highlighted(before, box) or not highlighted(after, box):
        return False
    return visual_rows.same_ink(np.asarray(before.crop(box), dtype=np.int16),
                                np.asarray(after.crop(box), dtype=np.int16), old, new)


def _tool_changed(before, after, box, mask):
    """核对选中底板及相邻同栏的图标。至多另一项撤销高亮，其余笔画应不变。"""
    if not _substantial(mask, box) or not _activated(before, after, box):
        return False
    from nowtime.adapters.vision import tool_grid
    x, y = center(box)
    size = max(box[2]-box[0], box[3]-box[1])
    l, t = max(0,x-size*5), max(0,y-size*5)
    area = l, t, min(before.width,x+size*5), min(before.height,y+size*5)
    try:
        # 同一图标的高亮描边和内部笔画只能算一项，与分页提名使用相同的去重逻辑。
        peers = tool_grid.ranked(before.crop(area), strict=True)
    except ValueError:
        return False
    prior = None
    for left, top, right, bottom in peers:
        peer = left+l, top+t, right+l, bottom+t
        u, v = center(peer)
        along, cross = sorted((abs(x-u), abs(y-v)), reverse=True)
        if not (1.1*size < along <= 4.5*size and cross <= .25*size
                and .6*size <= max(right-left, bottom-top) <= 1.5*size):
            continue
        if not _patch(mask, peer).any():
            continue
        if prior or not _activated(after, before, peer):
            return False
        prior = peer
    return True


def _in_bar(image, box):
    """只把边栏内成排、相近尺寸的孤立图标当工具，单个文字按钮不开放写入。"""
    x, y = center(box)
    l, t, r, b = box
    if not .60 <= (r-l)/(b-t) <= 1.65 or (r-l)*(b-t) < 56:
        return False
    # 限定完整图标。若包围框裁断了文字或同一笔画，周围四像素找不到连续底色。
    if l < 4 or t < 4 or r+4 > image.width or b+4 > image.height:
        return False
    patch = np.asarray(image.crop((l-4, t-4, r+4, b+4)), dtype=np.int16)
    surround = np.concatenate((patch[:4].reshape(-1,3), patch[-4:].reshape(-1,3),
                               patch[:, :4].reshape(-1,3), patch[:, -4:].reshape(-1,3)))
    if np.ptp(surround, axis=0).max() >= 25:
        return False
    for horizontal in (True, False):
        axis, cross = (x, y) if horizontal else (y, x)
        width, height = image.size if horizontal else image.size[::-1]
        step, size = (r-l, b-t) if horizontal else (b-t, r-l)
        if min(cross, height-cross) > min(180, height//4):
            continue
        # 将一列或一行投影到长轴，查找间隔明确的相邻图标。
        a, z = max(0,axis-5*step), min(width,axis+5*step)
        top, base = max(0,cross-size//2), min(height,cross+(size+1)//2)
        patch = image.crop((a, top, z, base) if horizontal else (top, a, base, z))
        data = np.asarray(patch, dtype=np.int16)
        if not horizontal:
            data = data.transpose((1,0,2))
        values = np.ptp(data, axis=0).max(axis=1) >= 30
        edges = np.where(np.diff(np.r_[False, values, False]))[0]
        for start, end in zip(edges[::2], edges[1::2]):
            if .4*step <= end-start <= 1.6*step and step*1.1 < abs(a+(start+end)//2-axis) < 4.5*step:
                return True
    return False


def _port(image, box):
    """连线端点须为紧凑近圆形实心插口，单纯文本、线段或实心方块不能成为端口。"""
    l, t, r, b = box
    if not .75 <= (r-l)/(b-t) <= 1.33 or not 6 <= max(r-l,b-t) <= 42:
        return False
    patch = np.asarray(image.crop(box), dtype=np.int16)
    h, w = patch.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    radius = ((2*xx+1-w)/w)**2 + ((2*yy+1-h)/h)**2
    near = np.abs(patch - patch[h//2, w//2]).max(axis=2) < 30
    return near[radius < .42].mean() > .84 and near[radius > 1.12].mean() < .4


def confirm_shape(image, target):
    """独立于模型判断。视觉几何只能否决候选，不能自己授权动作。"""
    if target.role == "tool" and not _in_bar(image, target.box):
        raise ValueError("未在工具栏内核实图标")
    if target.role == "connect":
        if not (_port(image, target.box) and _port(image, target.end)):
            raise ValueError("未核实成对端口")
        # 沿实际离散拖动位置查找第三个相似端口。中途接管可能在最后到达处抬起。
        x, y = center(target.box)
        u, v = center(target.end)
        for i in range(1, 12):
            a, b = round(x+(u-x)*i/12), round(y+(v-y)*i/12)
            patch = image.crop((a-9, b-9, a+10, b+10))
            if any(hi-lo >= 35 for lo, hi in patch.getextrema()):
                raise ValueError("拖动路径可能经过其它端口、已有连线或遮挡")
        # 输入端已有从另一方向延伸的线时，不可通过拖动将其替换。
        for box in (target.box, target.end):
            l, t, r, b = box
            region = np.asarray(image.crop((l-5,t-5,r+5,b+5)), dtype=np.int16)
            ring = np.concatenate((region[:4].reshape(-1,3), region[-4:].reshape(-1,3),
                                   region[:, :4].reshape(-1,3), region[:, -4:].reshape(-1,3)))
            if np.ptp(ring, axis=0).max() >= 35:
                raise ValueError("无法确认端口尚未接线")


def _new_stroke(before, after, mask, start, end):
    """对称差不能区分加线和删线，只计入操作后相对于原地背景新增的高对比笔画。"""
    if mask.sum() > 120000:
        return False
    rows, cols = np.nonzero(mask)
    h, w = mask.shape
    def contrast(image):
        """邻近像素中取对比度，纯色填回的旧线位置不再是前景。"""
        data = np.asarray(image)
        points = data[rows, cols].astype(np.int16)
        return np.maximum.reduce([
            np.abs(data[np.clip(rows+dy, 0, h-1), np.clip(cols+dx, 0, w-1)] - points).max(axis=1)
            for dx, dy in ((-4,0), (4,0), (0,-4), (0,4))])
    ink = np.zeros_like(mask)
    old, new = contrast(before), contrast(after)
    removed = (old >= 35) & (new < 20)
    for l,t,r,b in (start, end):
        removed &= (rows < t-5) | (rows >= b+5) | (cols < l-5) | (cols >= r+5)
    if removed.sum() > 3:
        return False
    ink[rows, cols] = (new >= 35) & (old < 35)
    return _linked(ink, start, end)


def _substantial(mask, box):
    """小色点、焦点闪烁、单根光标都不足以证明整个图标或选择边框变化。"""
    changed = _patch(mask, box)
    h, w = changed.shape
    return (changed.sum() >= max(12, .09*h*w) and changed.any(axis=0).sum() >= .55*w
            and changed.any(axis=1).sum() >= .55*h)


def _scrolled(before, after, box, downward):
    """验证列表中的多行内容按预期方向整体移动。保留有纹理的列，排除纯色背景。"""
    parts = []
    for frame in (before, after):
        # 内容与右侧滚动条滑块的位移方向相反。只从文字主体取平移证据，整框仍限制外部变化。
        l, t, r, bottom = box
        image = frame.crop((l, t, r-(r-l)//12, bottom)).convert("L")
        image.thumbnail((240, 360))
        parts.append(np.asarray(image, dtype=np.int16))
    a, b = parts
    if not downward:
        a, b = b, a
    cols = np.ptp(a, axis=0) > 30
    if cols.sum() < 6:
        return False
    a, b = a[:, cols], b[:, cols]
    base = np.abs(a-b).mean()
    if base < .8:
        return False
    def error(old, new):
        """同时检查正反移动，重复图案不能证明方向。"""
        return min(np.abs(old[i:]-new[:-i]).mean() for i in range(1, max(2, len(old)//2)))
    return error(a,b) < .5*min(base, error(b,a))


@dataclass(frozen=True)
class Target:
    """仅供本机解析的帧内目标。语义、可用通道和用户目标在上层独立复核。"""

    role: str
    key: str
    box: Box
    end: Box | None = None
    observation_only: bool = False

    @property
    def kind(self):
        """执行动作从已核实的目标类型派生。"""
        if self.role.startswith("scroll_"):
            return self.role
        return "drag" if self.end else "click"

    def evidence(self, image, *, overview=True):
        """输出全图和原图局部。次序固定，两个端点分别供复查。"""
        views = [jpeg(image)] if overview else []
        for box in (self.box, self.end):
            if box:
                small = self.role in ("tool", "layer", "toggle", "item", "connect", "menu", "find") and box[2]-box[0] <= 120
                region = neighborhood(image.size, box, 68 if small else 120)
                views.append(jpeg(image, region, mark=box, scale=3 if small else 1,
                                  corners=self.role in ("item", "toggle")))
        return views

    def changed(self, before, after):
        """核对角色对应的变化位置。业务语义、方向及无关项还需独立复查。"""
        if after.size != before.size:
            return False
        mask = _difference(before, after)
        count = mask.sum()
        if count < 6:
            return False
        if self.end:
            return _new_stroke(before, after, mask, self.box, self.end)
        if self.kind.startswith("scroll_"):
            inside = _patch(mask, self.box).sum()
            return (inside >= 20 and inside >= count*.7
                    and _scrolled(before, after, self.box, self.kind == "scroll_down"))
        if self.role == "toggle":
            old = visual_rows.switch_state(before, self.box)
            new = visual_rows.switch_state(after, self.box)
            return ({old, new} == {"checked", "unchecked"}
                    and _patch(mask, self.box).sum() == count)
        if self.role == "item":
            return visual_rows.item_changed(before, after, self.box, mask)
        if self.role == "layer":
            # 画布可以变化，目标可见性开关必须变化，相邻行同一列不得同时改变。
            l, t, r, b = self.box
            h = b-t
            others = mask[:max(0, t-h//2), l:r].sum() + mask[b+h//2:, l:r].sum()
            return _substantial(mask, self.box) and others < 4
        if self.role == "tool":
            return _tool_changed(before, after, self.box, mask)
        return _patch(mask, neighborhood(before.size, self.box, 80)).sum() >= 20
