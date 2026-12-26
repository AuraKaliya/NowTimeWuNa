"""仅从原图识别单个复选框和列表选中底板，独立于业务名称和模型回答。"""

import numpy as np


def _color(data):
    """用区域中位色估计底色，要求区域有足够背景留白。"""
    return np.median(data, axis=(0, 1)).astype(np.int16)


def _delta(a, b):
    """以任一颜色通道的偏差量度差异，先使用有符号整型避免回绕。"""
    return np.max(np.abs(a-b), axis=-1)


def _tick(stroke, width, height):
    """勾号的短边下行、长边上行。拒绝横线、不定态、叉号、加号及密集填充。"""
    yy, xx = np.nonzero(stroke)
    if len(xx) < 6 or stroke.mean() > .48 or np.ptp(xx) < .38*width or np.ptp(yy) < .28*height:
        return False
    columns = []
    for x in range(int(xx.min()), int(xx.max())+1):
        ys = yy[xx == x]
        if not ys.size or ys[-1]-ys[0] > height*.35 or np.diff(ys).max(initial=0) > 1:
            return False
        columns.append(ys.mean())
    line = np.asarray(columns)
    turn = int(line.argmax())
    return bool(.16*len(line) <= turn <= .60*len(line)
                and line[turn]-line[0] >= .09*height and line[turn]-line[-1] >= .25*height
                and line[0]-line[-1] >= .06*height
                and np.diff(line[:turn+1]).min(initial=0) >= -.65
                and np.diff(line[turn:]).max(initial=0) <= .65)


def switch_state(image, box):
    """只读有完整方形边框的空框或勾选符号，无法判定时返回未知。"""
    l, t, r, b = box
    w, h = r-l, b-t
    if (image.mode != "RGB" or min(w, h) < 12 or max(w, h) > 64 or abs(w-h) > .12*max(w, h)
            or l < 2 or t < 2 or r > image.width-2 or b > image.height-2):
        return None
    wide = np.asarray(image.crop((l-2, t-2, r+2, b+2)), dtype=np.int16)
    border = np.concatenate((wide[0], wide[-1], wide[:, 0], wide[:, -1]))
    if np.ptp(border, axis=0).max() >= 25:
        return None
    outer = np.median(border, axis=0)
    data = wide[2:-2, 2:-2]
    outline = np.concatenate((data[0], data[-1], data[:, 0], data[:, -1]))
    edge = np.median(outline, axis=0)
    if _delta(outer, edge) < 45:
        return None
    for side in (data[0], data[-1], data[:, 0], data[:, -1]):
        if (_delta(side, edge) < 28).mean() < .75:
            return None
    # 内框留出线宽。反白勾选和深色主题同样按本地底色判断。
    pad = max(2, round(.16*min(w, h)))
    inner = data[pad:-pad, pad:-pad]
    base = _color(inner)
    contrast = _delta(inner, base)
    if contrast.max() < 20:
        return "unchecked" if _delta(edge, base) >= 45 else None
    if contrast.max() < 50:
        return None
    return "checked" if _tick(contrast >= max(38, contrast.max()*.35), w, h) else None


def _label(image, box):
    """文本应在留白均匀的行内，左右邻域的底色必须相符。"""
    l, t, r, b = box
    w, h = r-l, b-t
    pad = max(3, h//4)
    if (image.mode != "RGB" or not 8 <= w <= 460 or not 8 <= h <= 100 or l < pad or t < 2
            or r+pad > image.width or b+2 > image.height):
        return None
    data = np.asarray(image.crop((l-pad, t, r+pad, b)), dtype=np.int16)
    sides = np.concatenate((data[:, :pad], data[:, -pad:]), axis=1)
    base = _color(sides)
    if (_delta(sides, base) > 20).mean() > .05:
        return None
    ink = _delta(data[:, pad:-pad], base) >= 42
    if (.04 <= ink.mean() <= .62 and ink.any(axis=1).sum() >= h*.5
            and ink.any(axis=0).sum() >= w*.48):
        return base
    return None


def item_evidence(image, box):
    """识别同行文本底色和两侧留白内的上下边界，保留色值供同列横向比对。"""
    base = _label(image, box)
    if base is None:
        return None
    l, t, r, b = box
    h = b-t
    pad = max(3, h//4)
    top, bottom = max(0, t-2*h), min(image.height, b+2*h)
    data = np.asarray(image.crop((l-pad, top, r+pad, bottom)), dtype=np.int16)
    sides = np.concatenate((data[:, :pad], data[:, -pad:]), axis=1)
    diff = _delta(sides, base)
    outside = np.flatnonzero((diff >= 25).mean(axis=1) >= .90)
    above, below = outside[outside < t-top], outside[outside >= b-top]
    if not above.size or not below.size:
        return "inactive", base
    a, z = int(above[-1]), int(below[0])
    if not (0 < a and z+1 < len(data) and h <= z-a-1 <= h*3.5):
        return None
    peers = sides[[a-1, a, z, z+1]]
    if _delta(peers, _color(peers)).max() > 20:
        return None
    if (diff[a+1:z] > 20).mean() > .05:
        return None
    return "selected", base


def item_state(image, box):
    """检查行高亮，单行证据还须与整列其它行交叉验证。"""
    observed = item_evidence(image, box)
    return observed[0] if observed else None


def same_ink(old, new, source, destination):
    """选区切换允许重新着色，文字、图标和其它可见笔画应保持原位。"""
    prev, now = _delta(old, source), _delta(new, destination)
    if ((prev < 10) & (now >= 42) | (now < 10) & (prev >= 42)).any():
        return False
    a, b = prev >= 42, now >= 42
    union = (a | b).sum()
    return union >= 6 and (a & b).sum() >= .90*union


def item_changed(before, after, box, mask):
    """必须是目标行和另一行完整交换高亮，拒绝新弹窗、文字修改和第三行变化。"""
    if item_state(before, box) != "inactive" or item_state(after, box) != "selected":
        return False
    source, destination = _label(before, box), _label(after, box)
    if _delta(source, destination) < 25:
        return False
    l, t, r, b = box
    # 同一行的旧底色和新底色方向一致。即使两行紧贴也必须可分成两个独立条带。
    ys = np.flatnonzero(mask.any(axis=1))
    xs = np.flatnonzero(mask.any(axis=0))
    if not ys.size or len(ys) > 7*(b-t) or len(xs) < r-l+6:
        return False
    x, z = int(xs[0]), int(xs[-1])+1
    if x > l-3 or z < r+3:
        return False
    a, c = int(ys[0]), int(ys[-1])+1
    if (z-x)*(c-a) > 4_000_000:
        return False
    old = np.asarray(before.crop((x, a, z, c)), dtype=np.int16)
    new = np.asarray(after.crop((x, a, z, c)), dtype=np.int16)
    bands = []
    for first, second in ((source, destination), (destination, source)):
        # 检查两端和大部分行宽，局部着色、轮廓和文字高亮不能当作整行选中。
        match = (_delta(old, first) < 15) & (_delta(new, second) < 15)
        rows = np.flatnonzero((match.mean(axis=1) >= .48) & match[:, :2].all(axis=1)
                              & match[:, -2:].all(axis=1))
        if not b-t <= len(rows) <= 3.5*(b-t) or np.diff(rows).max(initial=0) > 1:
            return False
        if not same_ink(old[rows], new[rows], first, second):
            return False
        bands.append(rows)
    chosen, prior = bands
    return bool(a+chosen[0] <= t and a+chosen[-1]+1 >= b
                and abs(len(chosen)-len(prior)) <= 2
                and len(chosen)+len(prior) == len(ys)
                and not np.intersect1d(chosen, prior).size)
