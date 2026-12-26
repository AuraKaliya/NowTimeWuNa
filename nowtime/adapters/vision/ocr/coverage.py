"""对同一幅授权图做有界的分区重读，只在本地保存文字和未决区域。"""

from nowtime.core.observation import DesktopError, contained, intersects


_VERIFIED = .90


def _weak(rows):
    """识字组件会返回可展示但不足以排除同名的文字，这些框也需要覆盖证据。"""
    return [box for _, box, score in rows if score < _VERIFIED]


class Labels(list):
    """沿用 (名称、物理框、置信度) 列表，同时保留尚不能作为唯一性依据的区域。"""

    def __init__(self, rows, unread, region, *, verified=()):
        """把物理范围与无法确认的框绑定到本次读数，便于提交前按目标否决。"""
        super().__init__(rows)
        pending = (box for box in _weak(self) if box not in verified)
        self.unread = tuple(dict.fromkeys((*unread, *pending)))
        self.region = region


def _split(area):
    """横排文字优先分上下两块，交叠保留跨切线的整行。过小的区域不能无限细分。"""
    l, t, r, b = area
    w, h = r-l, b-t
    if h >= 96 and (h >= w/4 or w < 240):
        mid, pad = (t+b)//2, min(48, h//6)
        return (l,t,r,mid+pad), (l,mid-pad,r,b)
    if w >= 240:
        mid, pad = (l+r)//2, min(160, w//5)
        return (l,t,mid+pad,b), (mid-pad,t,r,b)
    raise DesktopError("局部文字过密，尚未核实完整区域，没有执行操作。")


def _physical(area, box):
    """将每页的归一化边界映射回同一客户区，保留微小框供未决检查。"""
    l, t, r, b = area
    x, y, u, v = box
    a, c = l+x*(r-l)//1000, l+u*(r-l)//1000
    d, e = t+y*(b-t)//1000, t+v*(b-t)//1000
    return a, d, max(a+1, c), max(d+1, e)


def _same(a, b):
    """交叠页只有同一物理行的近似重合框可合并。文字相同不能合并相邻行。"""
    return intersects(a, b) and all(
        min(a[i+2], b[i+2])-max(a[i], b[i]) >= .72*max(a[i+2]-a[i], b[i+2]-b[i]) for i in (0, 1))


def _append(rows, additions):
    """仅消去来自不同扫描的重复观测。同页重名、跨页矛盾以及较低置信度都必须保留。"""
    previous = len(rows)
    used = set()
    for text, box, score in additions:
        for i in range(previous):
            name, other, confidence = rows[i]
            if i not in used and _same(box, other):
                if text.casefold() != name.casefold():
                    raise DesktopError("重复观察的文字不一致，未能确认目标。")
                rows[i] = name, other, min(score, confidence)
                used.add(i)
                break
        else:
            rows.append((text, box, score))


def _partition(region, scan):
    """容量耗尽时先覆盖每个子区。禁止只看已返回的前半页，或因补扫丢掉原有反例。"""
    pending = [region]
    rows, complete, unread, edges = [], [], [], []
    for _ in range(15):  # 一张概览，最多分为八张完整页
        area = pending.pop(0)
        result = scan(area, 1)
        if "legacy" in result.limits:
            raise DesktopError("本机识字组件未提供覆盖信息，无法排除遗漏。")
        if result.limits:
            pending.extend(_split(area))
        additions = []
        for line in result.lines:
            box = _physical(area, line.box)
            # 页内裁断的字不能当成新名称，交给相邻页的完整框或局部补读核对。
            if any(a != r and abs(b-a) <= 2 for b, a, r in zip(box, area, region)):
                edges.append(box)
            elif min(box[2]-box[0], box[3]-box[1]) < 5:
                unread.append(box)
            else:
                additions.append((line.text.strip(), box, line.score))
        _append(rows, additions)
        if not result.limits:
            complete.extend(additions)
        unread.extend(_physical(area, box) for box in result.unread)
        if not pending:
            # 原先截断页中的信息仍能否决。完整子页全都漏掉的行必须补读，
            # 不能仅由一张截断页里的单个名称证明目标唯一。
            unread.extend(box for _, box, _ in rows if
                          not any(_same(box, peer) for _, peer, _ in complete))
            for box in edges:
                if not any(contained(box, (l-2,t-2,r+2,b+2)) for _, (l,t,r,b), _ in complete):
                    unread.append(box)
            return rows, complete, unread
    raise DesktopError("本机分区识字仍未覆盖全部区域，无法排除遗漏。")


def collect(region, scan):
    """优先补看容量遗漏，再把低分框放大重读。无文字回执不能抹去先前的未决证据。"""
    rows, complete, missing = _partition(region, scan)
    missing.extend(_weak(rows))
    l, t, r, b = region
    attempted = 0
    unread = []
    verified = set()
    for box in dict.fromkeys(missing):
        # 只有完整页上的一致读数才可免除补看。同一页重叠的另一段文字不是旁证。
        names = {name.casefold() for name, other, _ in rows if _same(box, other)}
        if any(score >= _VERIFIED and _same(box, other) and (not names or names == {name.casefold()})
               for name, other, score in complete):
            verified.add(box)
            continue
        x, y, u, v = box
        if attempted < 3 and min(u-x, v-y) >= 5:
            attempted += 1
            pad = max(8, v-y)
            area = max(l,x-pad), max(t,y-pad), min(r,u+pad), min(b,v+pad)
            # 放大只作用于小块，避免把大图放大再缩小。
            sample = scan(area, 2 if max(area[2]-area[0], area[3]-area[1]) <= 800 else 1)
            hits = [(line.text.strip(), bounds, line.score) for line in sample.lines
                    if intersects(box, bounds := _physical(area, line.box))]
            if (not sample.limits and len(hits) == 1 and hits[0][2] >= _VERIFIED and _same(box, hits[0][1])
                    and (not names or names == {hits[0][0].casefold()})
                    and not any(intersects(box, _physical(area, part)) for part in sample.unread)):
                # 合并时保留原置信度。补读只能排除不确定性，不能把低分目标升级为操作依据。
                _append(rows, hits)
                complete.extend(hits)
                verified.add(box)
                continue
        unread.append(box)
    return Labels(sorted(rows, key=lambda row: (row[1][1], row[1][0])), unread, region, verified=verified)


def require_coverage(lines, target):
    """只否决相关的未决框。与目标交叠、可能是同行状态或同列同名项时不能假定唯一。"""
    # 旧接口给出的纯列表没有补读记录。具名条目不能假定同列已核实，
    # 其它旧入口仍由各自的独立检查处理。真实采集结果一律使用覆盖记录。
    uncertain = getattr(lines, "unread", ())
    if not hasattr(lines, "unread") and target.role in ("item", "layer", "toggle"):
        uncertain = _weak(lines)
    if not uncertain:
        return
    l, t, r, b = target.box
    row = [box for _, box, _ in lines if box[1] < b and t < box[3]]
    if not row and not target.role.startswith("scroll_"):
        # 整列未读到目标行时，不能借另一份局部读数抹掉整列的同名风险。
        raise DesktopError("目标行不明且还有未辨认的文字，无法排除同名目标。")
    for box in uncertain:
        x, y, u, v = box
        if intersects(target.box, box):
            raise DesktopError("目标区域仍有无法辨认的文字，未执行操作。")
        if target.role.startswith("scroll_"):
            continue
        if y < b and t < v and (target.role == "menu" or max(l-u, x-r) <= 8*max(b-t, v-y)):
            raise DesktopError("目标所在行仍有无法辨认的文字，未执行操作。")
        for left, top, right, bottom in row:
            # 其它行同列的短后缀不能丢失。不同列若字框尺寸也匹配，仍可能存在同名项。
            if (max(x,left) < min(u,right) or
                    (.6*(right-left) <= u-x <= 1.6*(right-left) and .6*(bottom-top) <= v-y <= 1.6*(bottom-top))):
                raise DesktopError("尚有未核实的同类文字，无法排除同名目标。")
