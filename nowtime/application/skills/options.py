"""已授权应用中的可回读显示选项。示范只保存目标状态，不保存点击坐标或控件编号。"""

from dataclasses import dataclass

from nowtime.application.actions import worklist
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import DesktopError


@dataclass(frozen=True)
class Display:
    """一项由用户审阅的显示偏好，重放时按当前窗口重新找唯一同名项。"""

    provider: str
    version: tuple
    edition: str
    label: str
    checked: bool
    scale = None
    values = ()

    def describe(self):
        return self.provider + (" · 勾选" if self.checked else " · 取消勾选") + self.label

    def export(self):
        return dict(provider=self.provider, version=list(self.version), edition=self.edition,
                    label=self.label, checked=self.checked)

    def matches(self, cap):
        return self.provider == cap.provider and self.version == cap.version

    def plugin(self):
        """显示选项只能由提供该类示范的已注册应用认领。"""
        for plugin in resolve("actions").objects.plugins:
            if (self.provider == plugin.name and getattr(plugin, "teaching", None) == "checkbox"
                    and self.edition == plugin.knowledge.edition and self.version[0] in plugin.knowledge.majors):
                return plugin
        raise DesktopError("此软件暂不支持演示显示选项。")


def restore(row):
    """不接受临时参数、模糊状态或用户界面注入的新字段。"""
    if (set(row) != {"provider", "version", "edition", "label", "checked"}
            or type(row["checked"]) is not bool or not isinstance(row["label"], str)
            or not 1 <= len(row["label"]) <= 60 or not row["label"].isprintable()
            or not isinstance(row["version"], list) or len(row["version"]) != 2
            or any(type(x) is not int or not 0 <= x < 100 for x in row["version"])):
        raise DesktopError("示范项目无效。")
    step = Display(**dict(row, version=tuple(row["version"])))
    step.plugin()
    return step


@dataclass(frozen=True)
class BoundOption:
    """同一页面的目标状态序列沿用已有的依赖检查、用户让出和新帧验证。"""

    goal: worklist.StateGoal
    cap: object

    @property
    def label(self):
        return self.goal.label

    def inspect(self, frame):
        """容器、页面身份或控件命中条件改变时停止。"""
        if (len(frame.snapshot.capabilities) != 1
                or frame.snapshot.capabilities[0].identity != self.cap.identity
                or frame.snapshot.capabilities[0].provider != self.cap.provider
                or frame.snapshot.capabilities[0].version != self.cap.version):
            raise DesktopError("演示页面已改变。")
        worklist.Checkbox.locate(frame.snapshot, self.label)
        return self.goal.inspect(frame)


def goals(steps, frame, cap):
    """有序设置目标。先核对所有项目，遗漏任何一项都不提交第一步。"""
    items = []
    for i, step in enumerate(steps):
        intent = dict(type="set_checked", target=step.label, checked=step.checked)
        goal = worklist.StateGoal.create(frame, intent)
        items.append(worklist.Step(BoundOption(goal, cap), tuple(range(i))))
    return worklist.Worklist(items)
