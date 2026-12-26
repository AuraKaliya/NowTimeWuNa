"""Blender 的窗口消息不能独立提供后台按钮位置，不能把用户指针借给节点拖动。"""


def pointer_limit(window_class, gesture):
    """仅限制 GHOST 的按键手势，允许只读观察和单独授权的专业对象路径。"""
    if window_class.casefold() == "ghost_windowclass" and gesture in ("click", "drag"):
        return "这个窗口会按系统鼠标位置处理按键，无法独立后台点击或拖动。没有发送操作。"
    return ""
