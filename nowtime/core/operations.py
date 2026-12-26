"""多种模型和本机规划共用的动作分类。执行前仍按资源逐项复核。"""

FILES = ("open", "move", "copy", "rename")
CONTROLS = ("set_checked", "select", "expand", "collapse", "set_range", "add_selection", "remove_selection")
REVIEWED = ("double_click", "right_click", "middle_click")
DIRECTED_KEYS = ("ctrl+a", "ctrl+left", "ctrl+right", "left", "right", "home", "end", "shift+home", "shift+end", "shift+left", "shift+right")
NAVIGATION = ("left", "right", "up", "down", "home", "end", "pageup", "pagedown")
TEXT_KEYS = ("ctrl+a", "ctrl+left", "ctrl+right", "shift+left", "shift+right", "shift+home", "shift+end")
