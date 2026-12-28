"""在本机区分说明文字和敏感字段。遮罩使用绝对物理像素，编码前转换到客户区。"""

import re
import unicodedata

from nowtime.adapters.windows.window import _SECRET
from nowtime.core.observation import FrameMoved, intersects

COLOR = (47, 49, 64)
_PADDING = 6
_FIELD = (r"(?:密码|口令|密钥|令牌|验证码|助记词|私钥|银行卡(?:号)?|安全码|"
          r"(?<![a-z])(?:password|passcode|passphrase|api[_ -]?key|secret|token|"
          r"private[_ -]?key|otp|cvv|pin code|security code)(?![a-z]))")
_ASSIGNMENT = re.compile(_FIELD + r"""["']?\s*(?:[:=]|为|是|\bis\b)\s*["']?[^\s"'<>]""", re.I)
_VALUE = re.compile(
    r"(?<![a-z0-9])sk-[a-z0-9_-]{12,}|\bbearer\s+\S{8,}|-----BEGIN [A-Z ]{0,36}PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_|github_pat_|xox[baprs]-)[a-z0-9_-]{16,}|"
    r"\beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}|"
    + _FIELD + r"\s+(?:[0-9]{4,}|(?=[a-z0-9_./+-]{12,})(?=[a-z0-9_./+-]*[0-9_./+-])[a-z0-9_./+-]+)", re.I)
_INPUT = re.compile(_FIELD, re.I)
_LABEL = re.compile(r"\s*" + _FIELD + r"\s*[:=]?\s*", re.I)


class Hidden(FrameMoved):
    """未能安全定位或采样期间敏感范围改变。本轮不允许发布任何像素。"""

    def __init__(self):
        super().__init__("敏感区域暂时无法确认，已暂停该帧。")


def exposed(text):
    """扫描完整原文，再裁剪公开名称。普通文档中的字段术语无需整页拦截。"""
    if not text:
        return False
    value = unicodedata.normalize("NFKC", text)
    return bool(_ASSIGNMENT.search(value) or _VALUE.search(value))


def private_title(text):
    """窗口根没有可分离的字段边界。拒绝含具体值或仅标有敏感字段名的标题。"""
    return exposed(text) or bool(_LABEL.fullmatch(text))


def sensitive(node, ui):
    """密码标志优先，不取密码值。普通编辑框的缓存值仅作本机判定，绝不写入快照。"""
    if node.CachedIsPassword:
        return True
    name = node.CachedName or ""
    if exposed(name) or exposed(node.CachedLocalizedControlType or ""):
        return True
    if node.CachedControlType in (50003, 50004):
        field = unicodedata.normalize("NFKC", name)
        if _INPUT.search(field) or _SECRET.search(field):
            return True
        value = node.GetCachedPropertyValueEx(ui.UIA_ValueValuePropertyId, True)
        if isinstance(value, str) and exposed(value):
            return True
    return False


class Areas:
    """只保存有限的局部范围。密码、原值、字段标签和坐标均不提供给模型。"""

    def __init__(self, rect):
        self.rect = rect
        self.boxes = set()

    def add(self, node):
        """无法定位、越过整个范围或区域过多时丢弃该帧，不能把空框当成安全。"""
        try:
            r = node.CachedBoundingRectangle
            box = r.left, r.top, r.right, r.bottom
        except (AttributeError, ValueError, TypeError) as exc:
            raise Hidden() from exc
        if any(type(v) is not int for v in box):
            raise Hidden()
        x, y, right, bottom = self.rect
        l, t, a, b = box
        if min(right, a) - max(x, l) < 2 or min(bottom, b) - max(y, t) < 2:
            raise Hidden()
        clipped = (max(x, l-_PADDING), max(y, t-_PADDING), min(right, a+_PADDING), min(bottom, b+_PADDING))
        if clipped == self.rect or len(self.boxes) >= 128:
            raise Hidden()
        self.boxes.add(clipped)

    def visible(self, nodes):
        """父级、重叠文本和重复暴露同一位置的节点一起去除，再由调用方分配编号。"""
        return tuple(node for node in nodes if not any(intersects(node.box, box) for box in self.boxes))

    def paint(self, image):
        """校验截图与观察来自同一客户区，再在原始像素中涂掉局部区域。"""
        x, y, r, b = self.rect
        if image.size != (r-x, b-y):
            raise FrameMoved("客户区尺寸变化，等待重新采样。")
        for l, t, a, bottom in self.boxes:
            image.paste(COLOR, (l-x, t-y, a-x, bottom-y))
