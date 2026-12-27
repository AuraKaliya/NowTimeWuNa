"""从标准 Qt 控件提取非内容配置。仅在独立软件离屏进程用合成数值验证可恢复性。"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QEvent, QPoint, QThread, Qt, qVersion
from PySide6.QtGui import QInputDevice, QPointingDevice, QStandardItemModel
from PySide6.QtWidgets import (QApplication, QCommonStyle, QDial, QSlider, QStyle, QStyleOptionSlider,
                               QStyledItemDelegate, QWidget)

from .native_slot import _Slot, _mouse, _state


_ROOT = Path(__file__).resolve().parents[2]
_WIDGETS = {kind.__name__: kind for kind in (QSlider, QDial)}
_PHASES = ("down", "move", "move", "up")
_REQUIRED = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                 QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1")


@dataclass(frozen=True)
class Profile:
    """仅含构造同配置空白控件所需的 Qt 元数据，无对象名、鼠标轨迹、内容和当前值。"""

    kind: str
    style: str
    version: str
    scale: float
    width: int
    height: int
    low: int
    high: int
    single: int
    page: int
    vertical: bool
    rtl: bool
    inverted: bool
    inverse_keys: bool
    variant: int
    interval: int


def describe(widget):
    """只为框架标准类建立描述，绝不加载宿主的自定义类或样式插件。"""
    app = QApplication.instance()
    if (not isinstance(app, QApplication) or app.platformName() != "offscreen"
            or app.thread() != QThread.currentThread() or type(widget) not in _WIDGETS.values()
            or type(app.style()) is not QCommonStyle or app.styleSheet()
            or not widget.hasTracking() or widget.style() is not app.style()
            or widget.styleSheet() or widget.minimum() >= widget.maximum()):
        return None
    sliding = type(widget) is QSlider
    return Profile(type(widget).__name__, app.style().name(), qVersion(), widget.devicePixelRatioF(),
                   widget.width(), widget.height(), widget.minimum(), widget.maximum(), widget.singleStep(),
                   widget.pageStep(), widget.orientation() == Qt.Vertical, widget.layoutDirection() == Qt.RightToLeft,
                   widget.invertedAppearance(), widget.invertedControls(),
                   widget.tickPosition().value if sliding else int(widget.wrapping()),
                   widget.tickInterval() if sliding else int(widget.notchesVisible()))


def _allowed(p):
    """约束构造成本和样式，不能从描述加载代码。"""
    return (p.kind in _WIDGETS and p.style in ("fusion", "windows", "windowsvista", "windows11")
            and p.version == qVersion() and type(p.scale) is float and 0.5 <= p.scale <= 4
            and all(type(n) is int for n in (p.width, p.height, p.low, p.high, p.single,
                                              p.page, p.variant, p.interval))
            and all(type(b) is bool for b in (p.vertical, p.rtl, p.inverted, p.inverse_keys))
            and 12 <= min(p.width, p.height) and max(p.width, p.height) <= 2048
            and -(2**30) <= p.low < p.high <= 2**30-1 and p.high-p.low >= 16
            and 0 <= min(p.single, p.page, p.interval) and max(p.single, p.page, p.interval) < 2**31
            and 0 <= p.variant <= 3)


@lru_cache(maxsize=24)
def calibrate(profile):
    """同一配置仅探测一次。子进程只有合成试件，失败不回退到真实控件试按。"""
    if not isinstance(profile, Profile) or not _allowed(profile):
        return None
    tmp = str(_ROOT / "build" / "tmp")
    env = dict(os.environ, **_REQUIRED, QT_SCALE_FACTOR=str(profile.scale), TEMP=tmp, TMP=tmp)
    try:
        proc = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", __name__],
                              input=json.dumps(asdict(profile)), env=env, cwd=_ROOT, text=True,
                              capture_output=True, encoding="utf8", timeout=10,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        report = json.loads(proc.stdout)
        if not proc.returncode and report["profile"] == asdict(profile):
            return report["slices"], report["borrowed"], report["external"]
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        pass
    return None


@contextmanager
def _sample(p, initial):
    """进程内仅有一个空白窗口，每次试验新建一份同版 Qt 控件。"""
    app = QApplication.instance()
    root = QWidget()
    root.resize(p.width+40, p.height+40)
    w = _WIDGETS[p.kind](root)
    w.setGeometry(20, 20, p.width, p.height)
    w.setRange(p.low, p.high)
    w.setSingleStep(p.single)
    w.setPageStep(p.page)
    w.setLayoutDirection(Qt.RightToLeft if p.rtl else Qt.LeftToRight)
    w.setOrientation(Qt.Vertical if p.vertical else Qt.Horizontal)
    w.setInvertedAppearance(p.inverted)
    w.setInvertedControls(p.inverse_keys)
    if type(w) is QSlider:
        w.setTickPosition(QSlider.TickPosition(p.variant))
        w.setTickInterval(p.interval)
    else:
        w.setWrapping(bool(p.variant))
        w.setNotchesVisible(bool(p.interval))
    w.setValue(initial)
    try:
        root.show()
        w.setFocus()
        app.processEvents()
        if describe(w) != p or app.focusWidget() is not w or app.allWindows() != [root.windowHandle()]:
            raise RuntimeError("样本配置不等价")
        yield w
    finally:
        root.close()
        root.deleteLater()
        app.sendPostedEvents(root, QEvent.DeferredDelete)


def _route(w, side):
    """按原生手柄大小生成偏心起点和相反方向的位移；角度控件使用相对尺寸。"""
    if type(w) is QSlider:
        opt = QStyleOptionSlider()
        w.initStyleOption(opt)
        rect = w.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, w)
        horizontal = w.orientation() == Qt.Horizontal
        axis = QPoint(1, 0) if horizontal else QPoint(0, 1)
        offset = max(1, (rect.width() if horizontal else rect.height())//4)
        sign = 1 if side else -1
        initial = rect.center()+axis*(sign*offset)
        distance = (w.width() if horizontal else w.height())//6
        if not rect.contains(initial) or distance < 3:
            raise ValueError("行程不足")
        start, middle, end = initial, initial+axis*(sign*distance//2), initial-axis*(sign*distance)
    else:
        x = 0.76 if side else 0.24
        start = QPoint(round(x*w.width()), round(.63*w.height()))
        middle = QPoint(round(x*w.width()), round(.38*w.height()))
        end = QPoint(round((x+.5)/2*w.width()), round(.18*w.height()))
    return [point.toTuple() for point in (start, middle, end, end)]


def _direct(widget, phase, point):
    """只向样本控件交付一个局部鼠标事件，不向系统发出输入。"""
    QApplication.sendEvent(widget, _mouse(widget, QPointingDevice.primaryPointingDevice(), phase, point))
    return _state(widget)


def _trial(profile, values, paths, reference, order, device, use_style):
    """两个方向的交错均要保持独立的实际单路结果，检测公开状态恢复后才显露的隐藏串扰。"""
    with _sample(profile, values[0]) as w:
        if use_style:
            from .handle_context import HandleContext
            handler = HandleContext(w, values[1])
        else:
            model = QStandardItemModel(2, 1, w)
            model.setData(model.index(1, 0), values[1])
            handler = _Slot(w, model, QStyledItemDelegate(w), device, True)
        tick = [0, 0]
        for side in order:
            n = tick[side]
            phase, xy = _PHASES[n], paths[side][n]
            if not side:
                actual = _direct(w, phase, xy)
            else:
                before = _state(w)
                if use_style:
                    value = handler.post(phase, xy)
                    actual = value, value, handler.held
                else:
                    model.setData(model.index(0, 0), w.value())
                    actual = handler.post(phase, xy)
                if _state(w) != before:
                    return False
            if actual != reference[side][n]:
                return False
            tick[side] += 1
        return True


def _qualify(profile):
    """先获得独立轨迹，再评价候选。保留失败数量，只有全覆盖才允许此配置进入下一层。"""
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if app.platformName() != "offscreen" or not app.setStyle(profile.style):
        raise RuntimeError("需要匹配的离屏环境")
    device = QPointingDevice("sample", 9013, QInputDevice.Mouse, QPointingDevice.Generic,
                             QInputDevice.Position, 1, 3, "trial", parent=app)
    span = profile.high-profile.low
    values = [profile.low+span//3, profile.high-span//3]
    paths, reference = [], []
    for side, initial in enumerate(values):
        with _sample(profile, initial) as w:
            path = _route(w, side)
            states = [_direct(w, phase, point) for phase, point in zip(_PHASES, path, strict=True)]
            if (not all(w.rect().contains(QPoint(*p)) for p in path)
                    or [s[2] for s in states] != [True, True, True, False] or states[1][0] == states[2][0]):
                raise ValueError("样本没有产生有效操作")
            paths.append(path)
            reference.append(states)
    orders = ((0, 0, 1, 1, 1, 1, 0, 0), (1, 0, 1, 0, 0, 0, 1, 1),
              (0, 1, 0, 1, 1, 0, 1, 0), (1, 1, 0, 0, 1, 0, 0, 1))
    counts = []
    for external in (False, True):
        if external and profile.kind != "QSlider":
            counts.append(None)
            continue
        counts.append(sum(_trial(profile, values, paths, reference, order, device, external) for order in orders))
    return dict(profile=asdict(profile), slices=len(orders), borrowed=counts[0], external=counts[1])


if __name__ == "__main__":
    if QApplication.instance() or any(os.environ.get(k) != v for k, v in _REQUIRED.items()):
        raise RuntimeError("需要专用离屏进程")
    config = Profile(**json.loads(sys.stdin.read(2048)))
    if not _allowed(config):
        raise ValueError("样本描述不在允许范围")
    print(json.dumps(_qualify(config)))
