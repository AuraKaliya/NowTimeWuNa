"""只读接入两套既有宿主。数值经单向管道流向独立原生工具，宿主不接收工具输出。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time


BUILD = Path(__file__).resolve().parents[3] / "build"
OUT = BUILD / "pointer-lab-visibility"
HOST = BUILD / "pointer-lab-plugin5"
FILES = {"draft": OUT / "generic/draft.dll",
         **{f"worker{n}": OUT / f"worker{n}.exe" for n in (5, 6)},
         **{k: HOST / k.capitalize() / f"{k}_host5.exe" for k in ("gesture", "portable")}}


def require(ok, reason):
    """失败时停止，不以空报告或部分轨迹替代完成。"""
    if not ok:
        raise ValueError(reason)


class Study:
    """只接受本项目构建脚本已核实的实验原件。各进程不继承宿主桌面的 Qt 配置。"""

    def __init__(self, qt5, scale, hashes):
        require(scale in ("1", "1.25", "1.5", "2"), "scale")
        self.scale = scale
        self.hashes = hashes
        self.qt5 = Path(qt5).resolve(strict=True)
        self.qt6 = BUILD / "venv/Lib/site-packages/PySide6"
        for name in FILES:
            self.verify(name)

    def verify(self, name):
        """运行前比对文件及实际目录，拒绝替换。"""
        p = FILES[name]
        require(p.resolve(strict=True) == p and sha256(p.read_bytes()).hexdigest() == self.hashes[name], name)

    @contextmanager
    def process(self, name, *, scene=0, spec="", change="none", reference=False):
        """启动自建离屏进程，限时等待，异常时只释放本次创建的进程和管道。"""
        self.verify(name)
        is_worker = name in ("worker5", "worker6")
        qt = self.qt6 if name == "worker6" else self.qt5
        runtime = self.qt5 / "bin" if qt == self.qt5 else self.qt6
        system = Path(os.environ["SystemRoot"])
        env = dict(SystemRoot=str(system), WINDIR=str(system),
                   PATH=os.pathsep.join(map(str, (runtime, system / "System32", system))),
                   TEMP=str(BUILD / "tmp"), TMP=str(BUILD / "tmp"), QT_QPA_PLATFORM="offscreen",
                   QT_QUICK_BACKEND="software", QSG_RHI_BACKEND="software", QML_DISABLE_DISK_CACHE="1",
                   QT_PLUGIN_PATH=str(qt / "plugins"), QT_QPA_PLATFORM_PLUGIN_PATH=str(qt / "plugins/platforms"),
                   QT_STYLE_OVERRIDE="Fusion", QT_SCALE_FACTOR=self.scale)
        args = [str(FILES[name])]
        if is_worker:
            env["NOWTIME_DRAFT"] = "28"
        else:
            env.update(NOWTIME_NATIVE_FIXTURE="24", NOWTIME_NATIVE_PHASE="generic" if spec else "plain",
                       NOWTIME_LAB_SCENE=str(scene), NOWTIME_LAB_PASS="sample" if reference else "operate",
                       NOWTIME_LAB_CHANGE=change)
            if spec:
                self.verify("draft")
                args += ["-plugin", "nowtime-draft:" + spec]
                env["QT_PLUGIN_PATH"] = str(OUT) + os.pathsep + env["QT_PLUGIN_PATH"]
        with subprocess.Popen(args, cwd=FILES[name].parent, env=env,
                              stdin=subprocess.PIPE if is_worker else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            try:
                yield proc
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=3)

    def baseline(self, name, scene, **kw):
        """未加载观察端时单独取得界面、原件和交互输入。"""
        with self.process(name, scene=scene, **kw) as host:
            stdout, err = host.communicate(timeout=9)
            require(host.returncode == 0 and not err, (name, scene, host.returncode, err[:180]))
            return json.loads(stdout)

    def experiment(self, name, scene, grant, engine, change="none", *, lag=False):
        """预热后再启动宿主。工具不接收场景号、参考轨迹、源格、宿主标识或目标值。"""
        def stream(host, worker):
            """只通过控件配置、步号和结束决定。宿主报告留在独立验收侧。"""
            rows, evidence = [], []
            for line in host.stdout:
                row = json.loads(line)
                if row["kind"] != "scope":
                    evidence.append(row)
                    continue
                rows.append(row)
                fields = {"begin": ("profiles", "scale", "qt", "style", "measure"), "advance": ("number",), "end": ("reason",)}
                if lag and row.get("number") == 0:
                    time.sleep(.045)
                command = {k: row[k] for k in ("event", "at", *fields[row["event"]])}
                worker.stdin.write(json.dumps(command, separators=(",", ":")).encode("ascii")+b"\n")
                worker.stdin.flush()
            return rows, evidence

        with ThreadPoolExecutor(max_workers=2) as tasks, self.process("worker"+str(engine)) as worker:
            start = json.loads(tasks.submit(worker.stdout.readline).result(timeout=6))
            require(start["event"] == "ready" and start["qt"].split(".")[0] == str(engine), start)
            output = tasks.submit(worker.stdout.readlines)
            with self.process(name, scene=scene, spec=grant, change=change) as host:
                sending = tasks.submit(stream, host, worker)
                host.wait(timeout=9)
                rows, evidence = sending.result(timeout=2)
                require(host.returncode == 0 and len(evidence) == 1 and not host.stderr.read(),
                        ("host", name, scene, host.returncode, len(rows)))
            worker.stdin.close()
            worker.wait(timeout=3)
            delivered = [json.loads(line) for line in output.result(timeout=2)]
            require(worker.returncode == 0 and delivered and not worker.stderr.read(),
                    ("worker", worker.returncode, len(delivered), rows[-1:] if rows else "missing"))
        return dict(scene=scene, grant=grant, qt=start["qt"], ready=start["at"],
                    host=evidence[0], scope=rows, tool=delivered)


def grant(action, paths):
    """输入仅由已选路径、源格范围与本次意图组成。"""
    return action + "-" + "-".join(str(v) for p in paths for v in p["start"]+p["end"]+p["cell"])


def single(b):
    """原生单个手势宿主将基准轨迹和几何分开提供。"""
    return dict(start=b["start"], end=b["end"], cell=b["source"], frames=b["reference"])


def compare(row, baseline, paths, action, reason, *, lag=False):
    """只在工具完成后读验收侧原件和参考轨迹。先分开判定取消、时间覆盖和数值精度。"""
    scope, tool = row["scope"], row["tool"]
    end, closed = scope[-1], tool[-1]

    def check(ok, message):
        require(ok, (row["scene"], row["grant"], row["qt"], message, end, closed))

    check(row["host"] == baseline, "host changed")
    check(all(item["kind"] == "scope" for item in scope), "unknown observation")
    check(all(a["at"] < b["at"] for a, b in zip(scope, scope[1:])), "unordered observations")
    check(row["grant"] == grant(action, paths), "grant")
    check(end["event"] == "end" and end["reason"] == reason and end["transaction"] == "unknown"
          and end["writes"] == 0, "boundary")
    check(closed["event"] == "closed" and closed["liveTools"] == 0 and closed["steps"] == end["steps"],
          "release")
    check(0 < row["ready"] <= scope[0]["at"] <= end["at"] <= closed["at"], "clock")
    frames = tool[:-1]
    check(bool(end["sameSource"]) == (scope[0]["event"] == "begin"), "scope")
    check(closed["expired"] == lag, "time")
    if not end["sameSource"]:
        check(len(scope) == 1 and not end["steps"] and not frames and not closed["preview"], "premature")
        return dict(status=reason, overlap=0)
    opened = scope[0]
    count = end["steps"]
    advances = scope[1:-1]
    check(opened["scale"] == baseline["scale"], "scale")
    check(len(paths) == len(opened["profiles"]) == len(opened["depths"]) == len(opened["measure"]), "profiles")
    check(len(advances) == count and all(s["number"] == i and s["held"] and s["event"] == "advance"
                                         for i, s in enumerate(advances)), "main input")
    complete = reason in ("preview", "discarded", "no_transaction")
    check((count == 14*len(paths)) == complete, "incomplete")
    if lag:
        check(not frames and not closed["preview"], "late frame retained")
        return dict(status="expired", overlap=0)
    check(len(frames) == count and len(closed["measure"]) == (count + 13) // 14, "lost step")
    expected = [v for path in paths for v in path["frames"]][:count]
    for i, frame in enumerate(frames):
        check(frame["number"] == i and frame["event"] == "frame"
              and advances[i]["at"] <= frame["at"] < scope[i+2]["at"], "not concurrent")
    same = [v["state"] for v in frames] == expected
    geometry = opened["measure"][:len(closed["measure"])] == closed["measure"]
    compatible = opened["qt"] == row["qt"] and geometry
    check(closed["compatible"] == compatible, "runtime or geometry")
    if compatible:
        check(same, "native trajectory mismatch")
    retained = compatible and reason == "preview"
    check(closed["preview"] == ([p["frames"][-1][0] for p in paths] if retained else []), "private candidate")
    return dict(status=reason if compatible else "diagnostic", overlap=count, same=same,
                geometry=geometry, retained=retained)


def run(study):
    """同一 SDK 与跨版本数值对照分别归档。独立保留每个主端完整报告。"""
    trials, controls = [], {}

    def trial(name, scene, baseline, paths, intent="view", expected="preview", engine=5, change="none", lag=False):
        proposal = grant(intent, paths)
        row = study.experiment(name, scene, proposal, engine, change, lag=lag)
        require(baseline["scale"] == float(study.scale) and baseline["kind"] == (
            "host" if name == "gesture" else "portable"), "control")
        row["check"] = compare(row, baseline, paths, intent, expected, lag=lag)
        row["kind"] = name
        row["change"] = change
        trials.append(row)

    # 三种工具、方向与两条代理链，以及等量换绑、重绘和主动轮询。
    for scene in (0, 11, 22, 3, 14, 1900, 2000, 4322, 4900, 5011, 5122, 5300):
        b = controls[str(scene)] = study.baseline("gesture", scene)
        p = [single(b)]
        trial("gesture", scene, b, p)
        if scene < 100:
            trial("gesture", scene, b, p, engine=6)
        if scene == 5300:
            trial("gesture", scene, b, p, "drop", "discarded")
            trial("gesture", scene, b, p, "apply", "no_transaction")
            trial("gesture", scene, b, p, lag=True)
    for scene, reason in ((100, "takeover"), (300, "takeover"), (600, "takeover"), (1100, "scope"),
                          (2300, "replaced"), (2500, "covered"), (2600, "covered")):
        b = controls[str(scene)] = study.baseline("gesture", scene)
        trial("gesture", scene, b, [single(b)], expected=reason)

    # 第二个已编译宿主的三件工具来自同一工作表，备用表恰好同值。
    scene = {"1": 27, "1.25": 46, "1.5": 71, "2": 94}[study.scale]
    ref = controls["reference"] = study.baseline("portable", scene, reference=True)
    paths = ref["paths"]
    ordinary = controls["none"] = study.baseline("portable", scene)
    trial("portable", scene, ordinary, paths)
    trial("portable", scene, ordinary, list(reversed(paths)), engine=6)
    trial("portable", scene, ordinary, paths, "apply", "no_transaction")
    trial("portable", scene, ordinary, [paths[0], ref["backup"]], expected="different_source")
    trial("portable", scene, ordinary, [paths[1], paths[1]], expected="duplicate")
    for change, reason in (("restore", "takeover"), ("rebind", "rebound")):
        other = controls[change] = study.baseline("portable", scene, change=change)
        require(other["interruption"], "no intervention")
        trial("portable", scene, other, paths, expected=reason, change=change)
    return dict(scale=study.scale, hashes=study.hashes, controls=controls, trials=trials)


if __name__ == "__main__":
    print(json.dumps(run(Study(sys.argv[1], sys.argv[2], json.load(sys.stdin))),
                     allow_nan=False, separators=(",", ":")))
