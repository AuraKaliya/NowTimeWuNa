"""已授权的资源管理器文件视图。模型只能选择用户提出的操作和视图中实际存在的项目。"""

from dataclasses import replace
from pathlib import Path
import re
import stat
from time import monotonic

from nowtime.adapters.apps.explorer import controls, files, file_tasks
from nowtime.adapters.windows import foreground, input_focus
from nowtime.core.observation import DesktopError, Frame, Takeover


def grants(words, names, folders):
    """把文件名、动词和目的地按子句绑定。动态附件还要由来源窗口单独核对。"""
    words = re.sub(r'「[^」]*」|“[^”]*”|"[^"]*"', lambda m: m[0] if not re.search("移动|复制", m[0]) else "引述", words)
    if re.search(r"不要(?!覆盖)|取消|禁止|不许|不得|别(?:再|把|将|动|复制|移动)|保留(?:源文件|原件).*?移动", words):
        return []
    result = []
    for part in re.split(r"[，,。；;\n]|然后|接着|再把|再将", words):
        hit = re.fullmatch(r"(.*?)(复制|移动)(?:到|进|至|入)(.+)", part.strip())
        if not hit:
            if re.search(r"(?:移动|复制)(?:到|进|至|入)", part):
                return []
            continue
        raw, verb, dest = hit.groups()
        targets = [f for f in folders if dest.strip(' 「」“”"') in (f, f+'文件夹', f+'目录')]
        if len(targets) != 1:
            return []
        # 句法前缀只能消费一次。将军.txt、把手.txt 等名称不能被当作额外动词。
        raw = raw.removesuffix("各")
        stripped = re.sub(r"^(?:请)?(?:帮我)?(?:查到后|最后|先|再|同时|在文件夹中)?(?:把|将)?", "", raw, count=1)
        if stripped != raw and raw.split("、")[0] in names:
            if stripped.split("、")[0] in names:
                return []
        else:
            raw = stripped
        for entry in raw.split("、"):
            entry = entry.strip(' 「」“”"')
            if entry in ("该附件", "这个附件", "所查附件", "对应附件"):
                result.append((verb, None, targets[0]))
            elif entry in names:
                result.append((verb, entry, targets[0]))
            else:
                return []
    return result


def identity(path):
    """拒绝符号链接、重解析和无法取得身份的项目，目录只比较身份。"""
    info = path.lstat()
    if (not info.st_ino or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise DesktopError("文件或目录身份不明确。")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) if stat.S_ISREG(info.st_mode) else (
        info.st_dev, info.st_ino)


class FileSurface:
    """只绑定一个明确的 Shell 文件视图，目的地必须是同视图可见子目录。"""

    def __init__(self, snap, words, stop):
        """枚举获准列表的可见行。路径、句柄及其它目录内容不进入模型。"""
        self.hwnd, self.snap, self.stop = snap.hwnd, snap, stop
        self.items, self.folders, self.received = {}, {}, {}
        self.keys = {}
        self.parent = None
        self.words = words
        with controls.apartment(snap), foreground._session() as api:
            for node in snap.controls:
                if node.role not in (50007, 50029) or not node.enabled or node.blocked or not node.runtime_id:
                    continue
                if len(self.keys) >= 32:
                    raise DesktopError("文件列表较大，请缩小范围再分步整理。")
                entry = files._entry(api, snap, node, stop, ordinary=True)
                if self.parent is None:
                    self.parent = entry.folder
                    self.parent_id = identity(self.parent)
                if entry.folder != self.parent or entry.path.name in self.keys:
                    raise DesktopError("文件视图不唯一。")
                key = entry.path.name
                obj = identity(entry.path)
                self.keys[key] = (node.name, node.runtime_id)
                if len(obj) == 2:
                    self.folders[key] = obj
                elif not files._dangerous(entry.path.suffix):
                    self.items[key] = obj
        self.requests = grants(words, self.items, self.folders)
        if not self.requests or len(self.requests) > 12:
            raise DesktopError("请指定可见的完整文件名或查询所得的附件，以及目标子文件夹。")
        self.options = {}
        self.done = set()
        self.moved = set()
        self.conflicts = set()
        for verb, name, folder in self.requests:
            for src in ([name] if name else self.items):
                if (self.parent / folder / src).exists():
                    self.conflicts.add((folder, src))

    def validate(self):
        """每轮重查绑定对象，拒绝同名替换和外部修改。"""
        foreground._checkpoint(self.stop)
        if identity(self.parent) != self.parent_id:
            raise Takeover("共享目录已改变。")
        for key, stamp in {**self.items, **self.folders}.items():
            path = self.parent / key
            if (path.exists() if key in self.moved else identity(path) != stamp):
                raise Takeover("文件或文件夹已改变。")
        for (dest, name), stamp in self.received.items():
            if identity(self.parent / dest / name) != stamp:
                raise Takeover("已交付的文件发生变化。")

    def _refresh(self):
        """移动后等待同一视图刷新，不沿用旧行号。"""
        until = monotonic() + 3
        names = set(self.items).union(self.folders).difference(self.moved)
        while monotonic() < until:
            with foreground._session() as api:
                snap = foreground._observe(api, self.hwnd, False, expected=self.snap, stop=self.stop)
            rows = {(n.name, n.runtime_id) for n in snap.controls if n.enabled and not n.blocked}
            if all(self.keys[k] in rows for k in names) and all(self.keys[k] not in rows for k in self.moved):
                return replace(snap, activity=input_focus.activity(snap))
            if self.stop.wait(.09):
                break
        raise DesktopError("文件列表已变化或尚未刷新，已停止。")

    def observe(self):
        """只展示受授权的组合，不向模型公开未授权的路径。"""
        self.current = self._refresh()
        self.options = {}
        actions = []
        for i, (verb, name, folder) in enumerate(self.requests):
            if i in self.done:
                continue
            for src in ([name] if name else self.items):
                if src in self.moved or (folder, src) in self.received or (folder, src) in self.conflicts:
                    continue
                key = f"item-{i}-{list(self.items).index(src)}"
                self.options[key] = (i, verb, src, folder)
                actions.append({"id": key, "label": f"{verb}{src}至{folder}"})
        return {"actions": actions, "root": sorted(set(self.items)-self.moved),
                "已有同名，已排除": sorted(f"{folder}内的{name}" for folder, name in self.conflicts),
                "已核对": sorted(f"{folder}内的{name}" for folder, name in self.received)}

    def check_order(self, attachment):
        """保留用户指定的先后关系，不把冲突当成已完成。"""
        for i, (_, name, dest) in enumerate(self.requests):
            if i in self.done:
                continue
            actual = name or attachment
            if (dest, actual) in self.conflicts:
                if "跳过" in self.words:
                    continue
                raise DesktopError("目标中已有同名项目，未覆盖。")
            return i, actual
        return None

    def authorize(self, key, value, attachment=None):
        """动态附件必须与网页已验证的唯一件名逐字相同。"""
        if value or key not in self.options:
            raise ValueError("不接受自定义路径。")
        index, _, name, _ = self.options[key]
        if self.check_order(attachment) != (index, name):
            raise ValueError("来源或顺序与指定要求不符。")

    def perform(self, key, value, stop):
        """重新绑定已展示的源和目标，交由现有文件接口按真实身份执行和核对。"""
        index, verb, name, folder = self.options[key]
        self.validate()
        route = input_focus.require_background(foreground.foreground_root(self.hwnd))
        snap = self.current
        frame = Frame(1, snap.created, True, None, "", snap, snap.rect, autonomous=True)
        plan = file_tasks.direct_plan(frame, f"把{name}{verb}到{folder}")
        if (value or not isinstance(plan, file_tasks.NamedFile) or "to_id" not in plan.action
                or plan.action["type"] != {"复制": "copy", "移动": "move"}[verb]
                or Path(plan.identity.path) != self.parent / name
                or (plan.identity.device, plan.identity.inode, plan.identity.size, plan.identity.modified)
                != self.items[name]):
            raise DesktopError("文件与原授权不符。")
        plan = file_tasks.rebind(plan, self._refresh())
        self.validate()
        try:
            _, ok = files.execute(plan, stop, with_evidence=True)
        finally:
            input_focus.verify(route, input_focus.current(), self.hwnd)
        stamp = identity(self.parent / folder / name)
        if not ok or (stamp[:2] == self.items[name][:2]) != (verb == "移动"):
            raise DesktopError("未核实文件落点，请检查。")
        self.received[folder, name] = stamp
        if verb == "移动":
            self.moved.add(name)
        self.done.add(index)
        self.validate()
