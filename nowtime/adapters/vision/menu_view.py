"""根据菜单的常见布局提供候选线索。缺失时调用方可改用其它只读定位方法。"""

import re

from nowtime.adapters.vision import visual_labels as labels, visual_regions as pixels
from nowtime.adapters.vision.menu_labels import FILE, parts_for_label, requested
from nowtime.core.observation import DesktopError, intersects


_EXPORT = re.compile(r"(导出|export)\s*(?:\.?…|⋯|\.{3})?", re.I)


def proposal(image, goal, grant) -> pixels.Target | None:
    """用本机菜单区提出一个可复核的候选，候选本身不能触发输入或确认操作结果。"""
    if not requested(goal):
        return None
    grant.check(grant.frame)
    if not grant.options.visual_explore or not grant.options.source.vision:
        raise DesktopError("视觉探索权限已失效。")
    if image.mode != "RGB" or not labels.gpu_ocr.available():
        return None
    try:
        # 长菜单可能延伸到窗口下方。同一授权窗口先完整查重，标签与符号只在各自局部核验。
        lines = labels._read(image, (0, 0, *image.size), grant)
        grant.check(grant.frame)
        exports = [(text, box, score) for text, box, score in lines if _EXPORT.fullmatch(text)]
        if exports:
            if len(exports) != 1:
                return None
            text, box, score = exports[0]
            target = pixels.Target("find", "goal", box)
            labels.require_coverage(lines, target)
            parts = parts_for_label(image, box, menu=False)
            if not parts:
                return None
            if score < .9:
                # 高倍缩放下省略号可能被拆成两种标点。只有三点轮廓明确且
                # 去掉标点后的正文经过独立高分识别才可用于只读标注。
                if not text.endswith(".…") or score < .8:
                    return None
                (l,t,r,b), dots = parts
                pad = max(2,(b-t)//3)
                region = max(0,l-pad), max(0,t-pad), min(dots-1,r+pad), min(image.height,b+pad)
                clean = labels._read(image, region, grant)
                grant.check(grant.frame)
                labels.require_coverage(clean, target)
                if (len(clean) != 1 or clean[0][2] < .9 or not intersects(clean[0][1], box)
                        or clean[0][0].casefold() != _EXPORT.fullmatch(text)[1].casefold()):
                    return None
            if sum(labels._near(box, other) and other[2] >= box[0]-(box[3]-box[1])
                   and other[0] < box[2] for _, other, _ in lines) != 1:
                return None
            return target
        if any(re.search(r"导出|export", text, re.I) for text, _, _ in lines):
            return None
        files = [box for text, box, _ in lines if FILE.fullmatch(text)
                 and pixels.center(box)[1] <= min(120, image.height//6)]
        if len(files) == 1:
            box = pixels.locate(image, files[0], [0, 0, 1000, 1000], "menu")
            target = pixels.Target("menu", "file", box)
            labels.require_coverage(lines, target)
            if labels._named(lines, target, goal, image=image, grant=grant):
                return target
    except (OSError, ValueError, OverflowError):
        return None
    return None
