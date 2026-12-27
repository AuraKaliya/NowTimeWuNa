"""按工具能力描述交互约束。共享的边界调整协议供 Qt 与 Swing 使用，矩形选择供平面和分支视图使用。"""

from itertools import accumulate

from .interaction import Plan


def _geometry(state):
    """列身份必须唯一，读回的几何须与实际宽度相符。"""
    return (list(accumulate(state["widths"])) == state["edges"]
            and len(set(state["ids"])) == len(state["ids"]) == len(state["edges"])
            and state["edges"][-1] <= state["area"][0])


class Resize:
    """边界工具保持按下的逻辑列。前面的宽度发生变化时，将当前坐标还原到按下时的局部坐标系。"""

    def _free(self, state):
        """移动用户左边的列会推走用户所抓的边界，同列或此种依赖一律让给用户。"""
        down, _, up = state["owner_events"]
        if state["owner"] == -1:
            return down == up
        return (down == up + 1 and state["owner"] in state["ids"]
                and state["ids"].index(state["owner"]) < self.index)

    def begin(self, state, point):
        """根据当前原生几何定位最靠近边界的内侧像素，不能从列名或固定序号决定目标。"""
        if len(point) != 1 or not _geometry(state) or point[0]+1 not in state["edges"]:
            return False
        self.index = state["edges"].index(point[0]+1)
        self.target = state["ids"][self.index]
        self.left = state["edges"][self.index] - state["widths"][self.index]
        return self._free(state)

    @staticmethod
    def _shape(old, now):
        """列重排、布局和原生限宽变化均需要重新命中。"""
        return (_geometry(now) and all(old[key] == now[key] for key in ("ids", "area", "minimum", "maximum")))

    def stable(self, old, now, user_event):
        """多帧移动仅在全部变化都可归于原端已按下的列时通过。"""
        if not self._shape(old, now):
            return False
        changed = [key for key, a, b in zip(old["ids"], old["widths"], now["widths"]) if a != b]
        if not user_event:
            return not changed and now["revision"] == old["revision"]
        if not self._free(now):
            return False
        if user_event in ("move", "burst"):
            delta = [y-x for x, y in zip(old["resizes"], now["resizes"], strict=True)]
            owner = now["owner"]
            count = now["owner_events"][1] - old["owner_events"][1]
            return (owner == old["owner"] and owner in now["ids"] and changed in ([], [owner])
                    and old["owner_revision"] == now["owner_revision"]
                    and sum(delta) == delta[owner] == now["revision"] - old["revision"]
                    and len(changed) <= sum(delta) <= count and min(delta) >= 0)
        return (not changed and now["revision"] == old["revision"]
                and now["owner_revision"] == old["owner_revision"] + 1
                and (old["owner"] == -1 and now["owner"] != -1 if user_event == "down"
                     else old["owner"] != -1 and now["owner"] == -1))

    def plan(self, state, phase, point):
        """保持手柄相对边界的抓取位置，拒绝超出可验证范围或未收到最后一次移动。"""
        if len(point) != 1 or not self._free(state):
            return None
        i = self.index
        widths = list(state["widths"])
        left = state["edges"][i] - widths[i]
        size = point[0]+1-left
        if (not state["minimum"] <= size <= state["maximum"]
                or (phase != "move" and size != widths[i])
                or (phase != "down" and state["peer"] != self.target)):
            return None
        widths[i] = size
        if sum(widths) > state["area"][0]:
            return None
        return Plan((self.left+size-1,), widths)

    def confirm(self, before, after, phase, expected):
        """整组宽度、边界、变更次数、工具状态必须相符。"""
        resizes = list(before["resizes"])
        resizes[self.target] += int(expected != before["widths"])
        return (self._shape(before, after) and after["widths"] == expected and list(after["resizes"]) == resizes
                and after["peer"] == (-1 if phase == "up" else self.target)
                and after["revision"] == before["revision"] + int(expected != before["widths"]))


def _cell(state, point):
    """从实际可见矩形取得唯一命中，空白、折叠区和网格缝均不推断目标。"""
    if len(point) != 2:
        return None
    x, y = point
    hits = [(row, col) for row, col, left, top, w, h in state["rects"]
            if left <= x < left+w and top <= y < top+h]
    return hits[0] if len(hits) == 1 else None


def _owner_cells(state):
    """当前项即使没有进入选区也必须保护。"""
    return set(state["owner"]) | {state["owner_current"]}


class SelectRange:
    """按模型项而非可见文字区分选区，支持同一根下的完整矩形。"""

    def begin(self, state, point):
        """按下前先检查与用户的已有选择是否相交。"""
        self.anchor = _cell(state, point)
        return self.anchor is not None and self.anchor not in _owner_cells(state)

    @staticmethod
    def stable(old, now, user_event):
        """主端可在同一模型上继续选取，模型或区域布局本身变化则重新观察。"""
        # 真实选择和当前项的每次往返都会留下计数，不能只看最终矩形。
        count = (int(user_event == "down") + int(old["owner"] != now["owner"])
                 + int(old["owner_current"] != now["owner_current"]))
        return (user_event != "burst" and now["owner_revision"] - old["owner_revision"] == count
                and old["revision"] == now["revision"] and old["rects"] == now["rects"]
                and (not user_event or _owner_cells(now).isdisjoint(old["peer"])))

    def plan(self, state, phase, point):
        """本帧只许可不包含用户选择的完整区域，松手没有隐式移动。"""
        end = _cell(state, point)
        if end is None or (phase == "up" and state["peer_current"] != end):
            return None
        top, bottom = sorted((self.anchor[0], end[0]))
        left, right = sorted((self.anchor[1], end[1]))
        items = {(r, c) for r in range(top, bottom+1) for c in range(left, right+1)}
        visible = {(r, c) for r, c, *_ in state["rects"]}
        if not items <= visible or not items.isdisjoint(_owner_cells(state)):
            return None
        return Plan(point, (end, items))

    def confirm(self, before, after, phase, expected):
        """实际索引集合和活动端都需要核对。"""
        end, items = expected
        return (self.stable(before, after, None) and after["peer_current"] == end
                and set(after["peer"]) == items)
