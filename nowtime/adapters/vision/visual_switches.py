"""具名列表复选框，从本帧行、列及勾选状态取得三种独立证据。"""

from nowtime.adapters.vision import tool_grid, visual_items, visual_text as labels, visual_regions as pixels
from nowtime.adapters.vision.visual_rows import switch_state as state
from nowtime.core.observation import DesktopError, contained, intersects


def _beside(box, row):
    """只接受宽度与文字高度相近的独立同排开关，不能据距离认领远处按钮。"""
    l, t, r, b = box
    h = row[3]-row[1]
    gap = max(l-row[2], row[0]-r)
    return (labels.near(row, box) and .55*h <= b-t <= 1.8*h and 0 <= gap <= 3*h)


def _candidate(image, goal, lines):
    """整窗名称唯一、同排只含一个候选，且相邻文字行的同侧存在同形开关。"""
    if goal.kind != "toggle" or goal.result not in ("checked", "unchecked"):
        return None
    row = visual_items.unique_row(lines, goal.target)
    if not row or not contained(row, (0, 0, *image.size)):
        return None
    column = visual_items.neighbors(lines, row)
    if len(column) < 2:
        return None
    symbols = tool_grid.isolated(image, strict=True)
    around = [b for b in symbols if _beside(b, row)]
    # 一个开关的内外轮廓都可能成为候选。只接受外层，不允许从同排两个控制中任选一个。
    outer = [b for b in around if not any(c != b and contained(b, c) for c in around)]
    hits = [b for b in outer if state(image, b)]
    if len(hits) > 1:
        raise DesktopError("同一条目附近有多个开关，请先区分目标。")
    if not hits:
        return None
    box = hits[0]
    if any(intersects(box, b) or b != row and _beside(box, b) for _, b, _ in lines):
        return None
    if len(outer) != 1:
        return None
    # 已由文字列实测行距。只看直接相邻行，不能从单个开关的尺寸推断行距或隔行借证。
    x = pixels.center(box)[0]
    w, h = box[2]-box[0], box[3]-box[1]
    here = column.index(row)
    for index in (here-1, here+1):
        if not 0 <= index < len(column):
            continue
        other = column[index]
        peers = [b for b in symbols if _beside(b, other) and abs(pixels.center(b)[0]-x) <= .2*w
                 and (b[0] < other[0]) == (box[0] < row[0]) and abs(b[2]-b[0]-w) <= .2*w
                 and abs(b[3]-b[1]-h) <= .2*h and not intersects(b, box) and state(image, b)]
        if len(peers) == 1 and not any(intersects(peers[0], b) for _, b, _ in lines):
            return box
    return None


def proposal(image, goal, grant):
    """模型选中目标之前只读取本轮文字和可见轮廓，绝不自行切换。"""
    if (goal.kind != "toggle" or goal.result not in ("checked", "unchecked")
            or not grant.options.visual_explore or not grant.options.source.vision or image.mode != "RGB"):
        return None
    grant.check(grant.frame)
    lines = labels.read(image, (0, 0, *image.size), grant)
    grant.check(grant.frame)
    box = _candidate(image, goal, lines)
    if box:
        target = pixels.Target("toggle", "goal", box)
        labels.require_coverage(lines, target)
        return target
    return None


def check(image, target, goal, lines):
    """自由框选与本机提名使用同一份证据，点击位置必须是完整的开关轮廓。"""
    if target.role != "toggle" or target.key != "goal" or target.end is not None:
        return False
    labels.require_coverage(lines, target)
    return target.box == _candidate(image, goal, lines)
