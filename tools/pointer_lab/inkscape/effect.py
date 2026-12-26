"""Inkscape 随附 inkex 的内存扩展契约实验。只接受内置合成数据。"""
import io
import json
from pathlib import Path
import sys
from unittest.mock import patch


def _isolated(event, args):
    """实验不启动其它程序，不向外部服务发送数据。"""
    if event in ("subprocess.Popen", "os.system", "socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("拒绝本次进程外调用")


def _check(ok, part):
    """检查原生选择和输出 SVG，优化模式下仍执行。"""
    if not ok:
        raise RuntimeError(part)


_check(__name__ == "__main__" and len(sys.argv) == 1 and sys.flags.isolated, "使用专用启动器")
sys.addaudithook(_isolated)
extensions = Path(sys.executable).resolve().parents[1] / "share" / "inkscape" / "extensions"
sys.path.insert(0, str(extensions))
import inkex

_check(Path(inkex.__file__).resolve() == extensions / "inkex" / "__init__.py", "扩展库路径不符")


class Shift(inkex.EffectExtension):
    """由宿主提供的用户选区只参与冲突检测。第二路目标由独立参数提供。"""

    def add_arguments(self, parser):
        """接收本次扩展调用的完整目标和文档位移。"""
        parser.add_argument("--target", action="append", required=True)
        parser.add_argument("--offset", type=float, nargs=2, required=True)

    def has_changed(self, ret):
        """预检失败时即使库已经规范化了属性，也不允许输出任何回写数据。"""
        return ret is True and super().has_changed(ret)

    def effect(self):
        """先计算整组局部变换。只处理唯一、无子节点且与原选区无祖先交集的对象。"""
        self.before = tuple(e.get("id") for e in self.svg.selection)
        ids = self.options.target
        nodes = list(self.svg.iter())
        offset = inkex.Transform(translate=tuple(self.options.offset))
        changes = []
        if len(set(ids)) != len(ids) or set(self.before) != set(self.options.ids):
            return False
        for key in ids:
            matches = [item for item in nodes if item.get("id") == key]
            if len(matches) != 1:
                return False
            item = matches[0]
            if (not isinstance(item, inkex.ShapeElement) or len(item) or key in self.before
                    or any(parent.get("id") in self.before for parent in item.iterancestors())):
                return False
            parent = item.getparent().composed_transform()
            try:
                changes.append((item, -parent @ offset @ parent @ item.transform))
            except ZeroDivisionError:
                return False
        for item, transform in changes:
            item.transform = transform
        self.after = tuple(e.get("id") for e in self.svg.selection)
        return True


class NativeSave(Shift):
    """只恢复库默认的保存判定，用于演示显式拒绝仍可能产生输出。"""

    has_changed = inkex.EffectExtension.has_changed


def run(data, user, targets, cls=Shift):
    """通过 EffectExtension.run 走实际参数解析、选择绑定、输入及输出协议。"""
    effect = cls()
    output = io.BytesIO()
    args = ["--id=" + name for name in user] + ["--target=" + key for key in targets]
    with patch.object(sys, "stdin", io.BytesIO(data)):
        effect.run(args + ["--offset", "12", "-8"], output=output)
    _check(set(effect.before) == set(user), "用户选区未按参数绑定")
    if output.getvalue() and cls is Shift:
        _check(effect.before == effect.after, "用户选区被修改")
    return output.getvalue()


def inspect(data, ids):
    """重新解析实际返回文档，在两个局部点分别核对世界位移和无关属性。"""
    root = inkex.load_svg(io.BytesIO(data)).getroot()
    result = {}
    for key in ids:
        elem = root.getElementById(key, literal=True)
        coords = [list(elem.composed_transform().apply_to_point(p)) for p in ((0, 0), (4, 7))]
        result[key] = (coords, elem.get("fill"))
    return result


def probe():
    """同一合成作品中交换选择与目标，保留旧整图覆盖新编辑的负对照。"""
    svg = b"""<svg xmlns="http://www.w3.org/2000/svg" width="600" height="500">
      <g id="nested" transform="translate(200,50) rotate(90)">
        <rect id="a9" width="44" height="58" fill="red"/>
        <ellipse id="x20" cx="12" cy="32" rx="9" ry="7" transform="translate(50,5)"/>
      </g>
      <g transform="scale(2,4)">
        <path id="spare" d="M 20,3 H 90"/>
        <circle id="round" cx="28" cy="15" r="9" fill="blue"/>
      </g>
    </svg>"""
    ids = ("a9", "x20", "spare", "round")
    initial = inspect(svg, ids)
    trials = []
    for targets in (ids[::2], ids[1::2], ids[:2], ids[2:]):
        users = [k for k in ids if k not in targets]
        out = run(svg, users, targets)
        actual = inspect(out, ids)
        for key, (coords, fill) in initial.items():
            delta = (12, -8) if key in targets else (0, 0)
            expected = [[x + delta[0], y + delta[1]] for x, y in coords]
            _check(actual[key] == (expected, fill), "输出对象或变换不符")
        trials.append(dict(user=users, targets=targets, output=actual))
    cases = {"overlap": (["a9"], ["spare", "a9"]), "ancestor": (["nested"], ["round", "x20"]),
             "missing": (["a9"], ["spare", "missing"]), "duplicate": (["a9"], ["x20", "x20"])}
    raw = run(svg, *cases["overlap"], cls=NativeSave)
    _check(raw and inspect(raw, ids) == initial, "默认保存反例不成立")
    _check(raw == svg.replace(b"scale(2,4)", b"scale(2, 4)"), "输出变化超出父级变换规范化")
    for reason, (users, targets) in cases.items():
        _check(not run(svg, users, targets), "应当整组拒绝 " + reason)
    # 旧扩展输出保留原始红色，若直接覆盖则丢失随后用户改成的绿色。
    updated = svg.replace(b'fill="red"', b'fill="green"')
    before = run(svg, ["a9"], ["round"])
    fresh = run(updated, ["a9"], ["round"])
    _check(inspect(before, ids)["a9"][1] == "red" and inspect(fresh, ids)["a9"][1] == "green",
           "未能复现旧快照覆盖风险")
    _check(not run(updated, ["round"], ["round"]), "新选区接管后仍有输出")
    return dict(inkex=inkex.__version__, extension=inkex.EffectExtension.__name__,
                python=sys.version.split()[0], trials=trials, guards=list(cases) + ["takeover"],
                stale_snapshot=dict(old_output="red", latest_input="green", refreshed_output="green"),
                default_rejection_bytes=len(raw), explicit_rejection_bytes=0,
                live_host=False, native_undo_verified=False)


print(json.dumps(probe()))
