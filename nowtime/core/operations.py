"""多种模型和本机规划共用的动作分类。执行前仍按资源逐项复核。"""

# UIA 的可定位角色供观察、提交及未决动作识别共用。
SELECTION = frozenset((50007, 50013, 50019, 50024, 50029))
CLICKABLE = SELECTION | {50000, 50002, 50005, 50011, 50031}
FILES = ("open", "move", "copy", "rename")
CONTROLS = ("set_checked", "select", "expand", "collapse", "set_range", "add_selection", "remove_selection")
REVIEWED = ("double_click", "right_click", "middle_click")
DIRECTED_KEYS = ("ctrl+a", "ctrl+left", "ctrl+right", "left", "right", "home", "end", "shift+home", "shift+end", "shift+left", "shift+right")
NAVIGATION = ("left", "right", "up", "down", "home", "end", "pageup", "pagedown", "tab", "shift+tab")
TEXT_KEYS = ("ctrl+a", "ctrl+left", "ctrl+right", "shift+left", "shift+right", "shift+home", "shift+end")
