"""输入虚拟化专项。各进程分别验证设备、对象归属、原生控件、共享状态反例与独立画布工具。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import TestCase


_ROOT = Path(__file__).resolve().parents[2]


class PointerLab(TestCase):
    """全程软件渲染和合成输入。只检验专用 Qt 应用，不操作桌面。"""

    def probe(self, module, scale="1"):
        """不从命令行接收平台、场景、文件或窗口。"""
        temp = _ROOT / "build" / "tmp"
        temp.mkdir(exist_ok=True, parents=True)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                   QT_QUICK_BACKEND="software", QML_DISABLE_DISK_CACHE="1", QT_SCALE_FACTOR=scale,
                   TEMP=str(temp), TMP=str(temp))
        if module == "contact_probe":
            env["QML_NO_TOUCH_COMPRESSION"] = "1"
        if module == "nested_probe":
            # 旋转下局部脏区的抗锯齿边缘可能有一阶色差。全帧重绘后逐像素核对。
            env["QSG_SOFTWARE_RENDERER_FORCE_PARTIAL_UPDATES"] = "0"
        result = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m",
                                 "tools.pointer_lab." + module], cwd=_ROOT, env=env, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=40)
        self.assertEqual(result.returncode, 0, result.stderr[-1600:] or result.stdout[-900:])
        report = json.loads(result.stdout)
        storage = module in ("position_store_probe", "work_tx_probe")
        self.assertEqual(report["platform"], "sqlite" if storage else "offscreen")
        return report

    def test_work_transaction(self):
        """核实跨表联动、未释放的读取、同值接管和整批回滚，不靠提交状态推断作品完整。"""
        runs = self.probe("work_tx_probe")["runs"]
        self.assertEqual(set(runs), {"delete", "wal"})
        for run in runs.values():
            checks = run["controls"]
            self.assertEqual((len(run["trials"]), run["userWrites"]), (12, 192))
            for reason, cases in (
                    ("indirect", ("conditional_trigger", "anonymous_cascade", "same_column")),
                    ("reader", ("open_reader", "cursor_reader", "undo_reader")),
                    ("intent", ("same_value_intent", "cursor_intent", "undo_intent")),
                    ("observation", ("observer_lost", "base_lost", "untracked_cursor", "custom_cursor"))):
                for name in cases:
                    row = checks[name]
                    self.assertEqual((row["state"], row["reason"], row["attempts"]), ("refused", reason, 0), name)
            for key in ("SQLITE_CONSTRAINT_CHECK", "SQLITE_CONSTRAINT_UNIQUE"):
                self.assertEqual((checks[key]["state"], checks[key]["attempts"]), ("rolled_back", 2))
            self.assertEqual(checks["postcommit_unavailable"]["state"], "uncertain")
            for key in ("closed_reader", "unrelated_trigger", "other_row"):
                self.assertEqual(checks[key]["state"], "verified")

    def test_work_gestures(self):
        """原端不松手期间，两份工具预演在同一作品内原子发布；接管后不得撤回旧票。"""
        rows = self.probe("work_gesture_probe")["trials"]
        self.assertEqual(len(rows), 24)
        expected = {"revert": ["verified", "verified"], "linked": ["refused"],
                    "takeover": ["refused"], "late": ["verified", "refused"]}
        self.assertEqual({(r["tool"], r["swapped"], r["case"]) for r in rows},
                         {(t, s, c) for t in ("QSlider", "QDial", "QScrollBar")
                          for s in (True, False) for c in expected})
        for row in rows:
            self.assertEqual([x[0] for x in row["receipts"]], expected[row["case"]])
            for snapshot, owner in zip(row["snapshots"], row["owner"][-3:], strict=True):
                self.assertEqual((snapshot[0], snapshot[3]), (owner[0], 293))

    def test_storage_boundary(self):
        """区分同源、同驱动和跨层可见性，独立工具只能修改临时分支。"""
        data = self.probe("storage_boundary_probe")
        rows = data["runs"]
        self.assertEqual(len(rows), 144)
        for name, status in (("different_work", "different_work"), ("wrong_connection", "wrong_connection"),
                             ("different_connection", "different_connection"), ("wrong_grant", "scope"),
                             ("editor_aba", "interrupted"), ("mapping_aba", "interrupted"),
                             ("focus_aba", "interrupted"), ("revoked", "expired")):
            self.assertEqual([r["result"] for r in rows if r["case"] == name], [status]*6)
        for r in rows:
            if r["result"] in ("committed", "cancelled"):
                trace = r["trace"]
                self.assertEqual(trace[1]["disk"], trace[0]["disk"])
                self.assertNotEqual(trace[1]["driver"], trace[1]["disk"])
                if r["result"] == "committed":
                    self.assertNotEqual(trace[4]["editors"], trace[4]["disk"])
                self.assertEqual(trace[-1]["editors"], trace[-1]["disk"])
        self.assertEqual(len(data["motions"]), 6)
        for motion in data["motions"]:
            self.assertTrue(all(state[2] for state in motion["owner"][:-1]))
            self.assertFalse(motion["owner"][-1][2])
            self.assertEqual([f["value"] for f in motion["frames"]], sum(motion["reference"], []))
            for i, frame in enumerate(motion["frames"]):
                self.assertEqual(frame["draft"][i // 5], frame["value"])
                for reader in ("driver", "models", "editors", "disk"):
                    self.assertEqual(frame[reader], [620, 620])

    def test_pointer_devices(self):
        """两设备的交叉轨迹应保留真实的处理器状态，共用设备的反例须可复现。"""
        data = self.probe("quick_probe")
        for key, total in (("independent", 64), ("shared", 0)):
            self.assertEqual((data[key]["passed"], data[key]["cases"]), (total, 64))
        self.assertEqual(len(data["same_target"]), 2)
        self.assertTrue(all(c["second_moved_first_target"] for c in data["same_target"]))
        trace = data["independent"]["crossing_example"]
        self.assertTrue(any(all(step["active"]) for step in trace))
        self.assertFalse(any(trace[-1]["active"]))
        self.assertTrue(any(step["failed"] for step in data["shared"]["crossing_example"]))
        self.assertTrue(data["app_cache"]["passed"])
        self.assertEqual(len(data["app_cache"]["orders"]), 4)
        for row in data["app_cache"]["orders"]:
            self.assertTrue(row["passed"])
            self.assertEqual(len(row["grab_unobserved"]), 2)

    def test_ownership(self):
        """用户优先，接管与已过期调用分开。结果不明冻结后续操作。"""
        data = self.probe("quick_ownership")
        self.assertEqual((data["passed"], data["cases"]), (24, 24))
        self.assertEqual(data["failed"], [])
        self.assertEqual(set(data["passed_by_mode"]), {"pending", "held", "interrupt", "busy", "parallel", "delayed"})
        self.assertEqual(set(data["passed_by_mode"].values()), {4})
        self.assertEqual({tuple(case) for case in data["window_entry"]},
                         {(n, mode) for n in (0, 1) for mode in ("parallel", "takeover", "busy", "queued")})
        self.assertEqual(len(data["faults"]), 6)
        for row in data["faults"].values():
            self.assertTrue(row["frozen"])
            self.assertEqual(row["releases"], 0)
        self.assertEqual(data["orders"], {"cases": 250, "passed": 250, "both_active": 240, "failures": []})

    def test_widget_capture(self):
        """虚拟流的控件与窗口原始流交错。两边都必须产生真实控件值的变化。"""
        data = self.probe("widgets_probe")
        self.assertEqual((data["dual"], data["solo"], data["takeover"]), (32, 64, 4))
        self.assertEqual((data["interruption"], data["synthetic_compositions"], data["local_hover"]), (8, 4, 4))
        self.assertTrue(data["wheel_and_composition"] and data["reentry_blocked"])
        for trace in data["sample"]:
            self.assertNotEqual(trace[0][0], trace[-1][0])
            self.assertTrue(trace[0][1])
            self.assertFalse(trace[-1][1])

    def test_shared_scene_counterexample(self):
        """此处通过仅表示能复现原生图元的串扰。框架行为改变时需重新评估。"""
        data = self.probe("graphics_probe")
        self.assertEqual({(row["views"], row["route"]) for row in data["cases"]},
                         {(n, mode) for n in (1, 2) for mode in ("default", "direct", "mixed")})
        for row in data["cases"]:
            self.assertEqual((row["solo_passed"], row["solo_total"]), (2, 2))
            self.assertEqual((row["dual_passed"], row["dual_total"]), (0, 4))
            self.assertEqual(row["positions_passed"], 0)
            self.assertEqual(row["pixels_passed"], 0)
            if row["route"] != "default":
                for field in ("delivery", "anchor", "buttons", "grab"):
                    self.assertEqual(row[field + "_passed"], 4)
            self.assertTrue(any(frame["actual"] != frame["expected"] for frame in row["example"]["trace"]))

    def test_public_canvas_tool(self):
        """第二路使用应用接纳的工具，与两个原生处理器的对照分开。"""
        data = self.probe("public_probe", "1.25")
        self.assertEqual(data["scale"], 1.25)
        self.assertEqual({key: row["passed"] for key, row in data["layouts"].items()},
                         {"original": 16, "transform": 16, "cross": 16})
        self.assertEqual(data["selection"], ["idle", "group"])
        self.assertEqual(len(data["grid"]), 8)
        self.assertEqual(set(data["priority"]), {"takeover", "queued", "cancel", "selection",
                                                 "wrong_device", "camera", "hide", "external", "detached"})
        self.assertEqual(data["faults"], {"reentry": "frozen", "parent": "changed",
                                          "ancestor": "stale", "filter_removed": "frozen"})
        self.assertEqual(data["reparent"], {"before": "rejected", "active": "changed"})
        self.assertEqual(data["nested_takeover"], "frozen")
        for mode in ("queued", "takeover"):
            path = data["takeovers"][mode]
            self.assertEqual([step["held"] for step in path], [True, True, True, False])
            self.assertNotEqual(path[0]["pos"], path[1]["pos"])
            self.assertEqual(path[0]["pos"], path[-1]["pos"])

    def test_independent_tools(self):
        """共用画布上的选区、笔画、移动、文档和重放均独立观测。"""
        data = self.probe("board_probe")
        self.assertEqual(data["matrix"], {name: 16 for name in ("双选区移动", "两支画笔", "画笔与移动", "移动与画笔")})
        self.assertEqual(set(data["conflicts"]), {"queued", "overlay", "grab", "transient", "replace", "reset",
                                                 "model", "reselect", "params", "cancel", "camera", "hidden", "order",
                                                 "detached", "transform"})
        self.assertTrue(data["takeover"] and data["native_release"] and data["history_grab"])
        self.assertGreater(data["publication"]["geometry_checks"], 0)
        self.assertEqual(data["publication"]["publications"], 3)
        self.assertEqual(data["publication"]["mixed"], 0)
        rows = data["examples"]["用户接管"]
        self.assertNotEqual(rows[2]["preview"], rows[2]["document"])
        self.assertEqual(rows[2]["document"], rows[3]["document"])
        self.assertEqual(rows[3]["preview"], rows[3]["document"])
        self.assertEqual(rows[-1]["history"], {"primary": [1, 1], "secondary": [0, 0]})

    def test_transaction_history(self):
        """第二种业务值独立复验版本、来源、线程和撤销依赖。"""
        from tools.pointer_lab.journal_probe import probe
        data = probe()
        self.assertEqual((data["schedules"], data["overlap"]), (70, 68))
        self.assertEqual(set(data["cases"]), {"branch", "lineage", "rebuild", "takeover", "group", "thread"})

    def test_unmodified_text_controls(self):
        """检查原生文本光标、栈顶回放、合成预编辑及多视图接管。"""
        data = self.probe("text_probe")
        self.assertEqual(set(data["widgets"]), {"QTextEdit", "QPlainTextEdit"})
        for result in data["widgets"].values():
            self.assertEqual(result["edits"], 6)
            self.assertEqual(set(result["guards"]), {"transient", "same_text", "readonly", "disabled",
                                                      "cancel", "redo", "outer", "hide"})
            self.assertTrue(result["linked"] and result["preedit"])
            self.assertTrue(result["shared_history"] and result["nested_merged"])

    def test_single_tool_host(self):
        """只有一个原生工具时，主端已拖动仍能加入和退出，原宿主接收设置不能残留变化。"""
        report = self.probe("single_probe")
        self.assertEqual((report["orders"], report["stats"]), (250, {
            "together": 240, "joined": 55, "left": 120, "both": 21,
        }))
        start, held, removed = report["direct"]
        self.assertEqual(start, 0)
        self.assertNotEqual(start, held)
        self.assertEqual(held, removed)
        self.assertEqual(report["guards"]["repeated"], 24)
        self.assertEqual(set(report["guards"]["denied"]),
                         {"held", "right", "other", "primary", "axis", "history", "layer"})
        self.assertEqual(set(report["guards"]["layouts"]), {"edge", "center", "binding", "transform", "row"})
        self.assertEqual(set(report["guards"]["exits"]), {"close", "delete", "reentry"})
        interrupted = report["guards"]["interruptions"]
        self.assertEqual(interrupted["stop"], "cancelled")
        self.assertEqual((interrupted["cover"], interrupted["cross"]), ("conflict", "conflict"))
        for case in ("primary_aba", "aba", "history", "takeover", "lost", "parent"):
            self.assertEqual(interrupted[case], "unknown")
        self.assertEqual(len(report["examples"]), 24)
        for row in report["examples"]:
            frames = row["frames"]
            self.assertEqual(len(frames), 11)
            self.assertTrue(all(f["native"] == 1 for f in frames))
            self.assertTrue(any(all(f["active"]) and f["local"] for f in frames))
            self.assertFalse(frames[-1]["local"] or any(frames[-1]["active"]))
            self.assertEqual({i for i, (a, b) in enumerate(zip(frames[0]["nodes"], frames[-1]["nodes"])) if a != b},
                             {row["primary"], row["target"]})

    def test_native_receipts(self):
        """真实输入、原生命令公告、实际撤销范围和保存重载分别核实。"""
        trials = self.probe("receipt_probe")["trials"]
        self.assertEqual(set(trials), {"QTextEdit", "QPlainTextEdit"})
        for result in trials.values():
            a, b = result["blocks"]["separate"], result["blocks"]["joined"]
            self.assertEqual(a["second"], b["second"])
            self.assertNotEqual(a["undo"]["actual"], b["undo"]["actual"])
            self.assertEqual(a["redo"]["actual"], b["redo"]["actual"])
            self.assertEqual(len(result["losses"]), 8)
            plain, html = result["space"]["reload"]
            self.assertEqual(plain["normalized"], html["normalized"])
            self.assertFalse(plain["exact"])
            self.assertTrue(html["exact"])

    def test_discover_nested_canvas(self):
        """在窗口坐标下区分两个内容相同的作品，对照原生工具、当前栈、回放与销毁前收尾。"""
        data = self.probe("nested_probe", "1.25")
        self.assertEqual((data["scale"], data["orders"], data["simultaneous"]), (1.25, 250, 240))
        self.assertEqual(data["endings"], [["Close", True], ["DeferredDelete", True]])
        self.assertEqual(set(data["guards"]["_refuse"]), {
            "foreign_down", "overlay", "swap", "aba", "branch", "macro", "switch", "wrong",
            "missing", "second", "reparent", "singular", "clip",
        })
        self.assertEqual(set(data["guards"]["_interfere"]), {
            "late.clear", "late.push", "late.save", "linked", "outside", "takeover",
            "zoom", "switch", "foreign", "move_parent",
        })
        self.assertEqual(len(data["examples"]), 16)
        for row in data["examples"]:
            frames = row["frames"]
            self.assertEqual(len(frames), 15)
            self.assertEqual({f["other"] for f in frames}, {frames[0]["path"]})
            self.assertEqual(frames[0]["path"], frames[12]["path"])
            self.assertNotEqual(frames[0]["path"], frames[10]["path"])
            self.assertEqual(frames[10]["path"], frames[14]["path"])
            self.assertEqual([f["step"] for f in frames[-5:]], [2, 1, 0, 1, 2])
            self.assertEqual([f["clean"] for f in frames[-5:]], [False, False, True, False, False])

    def test_observable_history_boundaries(self):
        """可见变更和无通知的反例分开断言。保存仍要查看实际输出。"""
        data = self.probe("boundary_probe")
        self.assertEqual(len(data["macros"]["open"]), 3)
        self.assertTrue(data["documents"]["stackOnlyUnchanged"])
        self.assertFalse(data["documents"]["withGroupUnchanged"])
        self.assertTrue(data["documents"]["blockedSwitchUnchanged"])
        self.assertFalse(data["rebuild"]["rebindStaleAccepted"])
        self.assertTrue(data["saves"]["autosave"]["unchanged"])
        self.assertNotEqual(data["saves"]["idle"]["sinkBytes"], data["saves"]["autosave"]["sinkBytes"])
        saved = data["deferred"]
        self.assertEqual(saved["redo"], dict(clean=True, text=saved["saved"]))
        self.assertFalse(saved["undo"]["clean"])
        self.assertNotEqual(saved["undo"]["text"], saved["saved"])

    def test_native_vector_document(self):
        """同一路径两处连续变化，原生历史仅按实际松手顺序分笔，检查离线导出和保存点。"""
        data = self.probe("vector_probe")
        self.assertEqual((data["scale"], data["orders"], data["both_active"]), (1, 250, 240))
        self.assertEqual(set(data["guards"]), {"curve", "polygon"})
        for cases in data["guards"].values():
            self.assertEqual(set(cases), {
                "cold.absent", "cold.multiple", "cold.macro", "cold.pressed", "cold.active",
                "takeover.pending", "takeover.captured", "cross", "burst", "branch", "prior", "series",
                "startup", "export", "lost.user_write", "lost.aba", "lost.geometry", "lost.macro",
                "lost.save", "lost.stack", "replay.linked", "replay.transient", "hit.overlap",
                "hit.cover", "checkpoint.ok", "checkpoint.short", "checkpoint.error",
                "checkpoint.changed", "checkpoint.bypass",
            })
        self.assertEqual(len(data["examples"]), 16)
        for trace in data["examples"]:
            frames = trace["frames"]
            self.assertEqual(len(frames), 15)
            self.assertTrue(trace["both_active"] and any(sum(f["active"]) == 2 for f in frames))
            self.assertEqual([f["settled"] for f in frames], [True]+[False]*9+[True]*5)
            self.assertEqual([f["step"] for f in frames[-5:]], [2, 1, 0, 1, 2])
            paths = [f["path"] for f in frames]
            self.assertEqual(sum(a != b for a, b in zip(paths, paths[1:11])), 6)
            self.assertEqual(paths[12], paths[0])
            self.assertEqual(paths[11], paths[13])
            self.assertNotIn(paths[11], (paths[0], paths[10]))
            self.assertEqual(paths[14], paths[10])

    def test_shared_interaction_lifecycle(self):
        """两类工具共用上下文。检查连续动作、归属变化、延迟回调及移除后用户能否继续。"""
        report = self.probe("interaction_probe")
        for name in ("header", "table", "tree"):
            result = report[name]
            self.assertEqual(result["orders"], [125, 125])
            self.assertEqual(set(result["examples"]), {"user_first", "peer_first", "mixed"})
            self.assertTrue(all(len(path) == 10 for path in result["examples"].values()))
            self.assertEqual(report["root"][name], [{"bindings": 6 if name == "header" else 5,
                                                     "overlap": True, "after_close": True}] * 2)
        header = report["header"]
        self.assertEqual(header["renew"], [40, 40, 0])
        self.assertEqual(header["burst"], [["complete", 1, 64, 1, 1, 1, 1], ["conflict", 1, 64, 1, 1, 0, 0]])
        self.assertEqual(header["layout"], [82, 70, 77, 104, 67, 110, 124])
        self.assertEqual(len(header["trail"]), 96)
        self.assertTrue(all(a[0] != b[0] and a[2] != b[2] for a, b in zip(header["trail"], header["trail"][1:])))
        self.assertEqual(header["guards"], {
            "occupied": "conflict", "dependent": "conflict", "interior": "conflict", "recreate": "unknown",
            "ack": "unknown", "late": "unknown", "nested": "cancelled", "interrupt": "unknown", "thread": "cancelled",
            "transient": "conflict", "reorder": "conflict", "restore": "conflict", "displace": "conflict",
            "takeover": "conflict", "missed": "conflict", "limit": "conflict", "destroy": "unknown",
        })
        for name in ("table", "tree"):
            self.assertEqual(report[name]["guards"], dict.fromkeys(
                ("keys", "rebuild", "takeover", "intersect", "missing", "outside"), "conflict"))

    def test_continuous_editors(self):
        """真实原生工具分别处理拖选和键入，不以命令数代替回放与续写检查。"""
        data = self.probe("editor_probe")
        for kind in ("QTextEdit", "QPlainTextEdit"):
            result = data[kind]
            self.assertEqual(result["orders"], [125, 125])
            self.assertEqual(result["shared"], [[2, 5], [24, 22]])
            self.assertEqual(result["adjacent"], [2, 3])
            self.assertEqual(result["alternating"], 48)
            self.assertEqual(result["resume"], 4)
            self.assertEqual(result["same_line"], ["B-!346142889-Y"] * 2 + ["B-85234!89-Y"] * 2)
            self.assertEqual(result["endpoints"], [[17, 18], [17, 21]] + [[21, 18], [21, 21]] * 2)
            self.assertEqual(set(result["ime"]), {"same", "other", "held"})
            self.assertEqual(set(result["guards"]), {
                "takeover", "past", "cancel", "wrap", "readonly", "resize", "same_block", "new_view",
                "rebind", "history", "redo", "nested", "mutate", "outside", "missed_move", "reentrant", "reentered_back",
            })
            self.assertEqual(len(result["frames"]), 8)
            for frames in result["frames"]:
                self.assertEqual(len(frames), 13)
                side = frames[7]["action"].split()[0]
                other = "peer" if side == "user" else "user"
                self.assertEqual([row["action"] for row in frames[7:]],
                                 [f"{side} up", f"{side} type", f"{side} type", f"{other} move",
                                  f"{other} up", f"{other} type"])
                self.assertNotEqual(frames[9][other][1], frames[10][other][1])
                self.assertNotEqual(frames[7]["text"], frames[8]["text"])
                self.assertNotEqual(frames[8]["text"], frames[9]["text"])

    def test_unmodified_graphics_view(self):
        """用户在原场景多选拖动，第二路只在空白句柄中执行原生平移。"""
        data = self.probe("handle_probe")
        self.assertEqual(data["cases"], {"rect": 8, "ellipse": 8, "group": 8, "widget": 8})
        self.assertEqual(set(data["guards"]), {"cross_root", "foreign_stack", "queued", "reentry", "cancel",
                                                "selection", "overlay", "camera", "stack", "geometry",
                                                "wrong_device", "redo", "later_command", "later_geometry",
                                                "grab", "temporary_grab", "reattach", "hidden", "last_check"})
        for kind in ("move", "parent"):
            self.assertEqual(data["aba"][kind], {"unreported_accepted": True, "reported_blocked": True,
                                                  "signal_blocked": True})

    def test_scene_update_watch(self):
        """短暂变更、原生历史和生命周期通过异步回读核实，区分保守停止与成功平移。"""
        data = self.probe("scene_watch_probe")
        self.assertEqual(data["dual"], {"rect": 8, "ellipse": 8, "group": 8, "widget": 8})
        self.assertEqual(data["queued_control"], ["change", "same", "region"])
        expected = {f"{kind}.{action}.{phase}"
                    for kind in ("rect", "ellipse", "group")
                    for action in ("move", "parent", "same_parent", "rotation", "member" if kind == "group" else "shape")
                    for phase in ("before", "after", "queued")}
        self.assertEqual(data["restored"], dict.fromkeys(expected, "region"))
        self.assertEqual(data["history"], [[1, 0, 1, 2]] * 8)
        self.assertEqual(data["replay"], ["region", "region"])
        self.assertEqual(data["lifetime"], {"scene": "closed", "stack": "closed", "view": "closed", "clear": "region",
                                            "rebind": "revoked", "timeout": "timeout", "nested": "revoked"})
        self.assertEqual(data["boundary"], {
            "stop": "cancelled", "replace": "cancelled", "close": "closed", "preexisting": "dispatcher",
            "history": "revoked", "camera": "revoked", "touch": "revoked", "selection": "revoked",
            "unrelated": "committed", "last_check": "region", "destination": "region",
            "redraw": "region", "paint": "region", "blocked": "silent",
        })

    def test_single_drag_handler(self):
        """单处理器切换可出现像素完全正确却已经丢失另一端抓取的情况。"""
        rows = self.probe("singleton_probe")["rows"]
        self.assertEqual({(r["mode"], r["offset"]) for r in rows},
                         {(mode, off) for mode in ("switch", "restore", "persistent") for off in (True, False)})
        for row in rows:
            counts = row["passed"]
            self.assertEqual(len(row["serial"]), 2)
            self.assertEqual((counts["orders"], counts["both"], counts["all"]), (250, 0, 0))
            self.assertEqual((counts["hadGrab"], counts["keptGrab"]), (32, 0))
            self.assertEqual(counts["pixels"], 0 if row["offset"] else 140)

    def test_group_boundaries(self):
        """第二路结束以后，紧邻的主端续写也要可分开撤销。"""
        results = self.probe("edit_boundary_probe")["results"]
        self.assertEqual(set(results), {"QPlainTextEdit", "QTextEdit"})
        for row in results.values():
            self.assertEqual((len(row["trials"]), len(row["denied"])), (11, 15))
            self.assertTrue(all(d["peerKeys"] == 0 and d["status"] == "blocked" for d in row["denied"]))
            self.assertEqual(row["cold"][0]["snapshot"], row["cold"][1]["snapshot"])
            self.assertFalse(any(x["accepted"] for x in row["cold"]))
            self.assertEqual(row["reentry"]["continued"], "AYpC")
            self.assertEqual(row["reentry"]["status"], "unknown")
            frames = row["trials"][0]["frames"]
            self.assertEqual([f["text"] for f in frames if f["action"] == "undo"], ["Ap", "A", ""])
            self.assertEqual([f["text"] for f in frames if f["action"] == "redo"], ["A", "Ap", "ApCD"])
            self.assertEqual(row["controls"][1]["frames"][0]["text"], "A")
            self.assertEqual(len(row["keyboard"]), 7)
            for sample in row["keyboard"]:
                self.assertEqual((sample["mergedUndo"], sample["undo"]), ("A", "Ap"))
                self.assertEqual(sample["replay"][-1], sample["branch"])
            self.assertEqual([d["status"] for d in row["cursorGuards"]], ["blocked"] * 5)
            self.assertEqual(row["shortcuts"]["splits"], 0)
            self.assertEqual([d["status"] for d in row["deliveryFaults"]], ["unknown"] * 3)
            self.assertTrue(all(d["continued"] == "ApC" for d in row["deliveryFaults"]))

    def test_contact_comparison(self):
        """常规测试只验证重复移动对照。原生 Stationary 需另跑同版 SDK 专项。"""
        data = self.probe("contact_probe")
        self.assertFalse(data["strict"])
        self.assertEqual(data["counts"], {"orders": 500, "frames": 5000, "dual": 3360, "two_grabs": 2860,
                                           "extra_update": 3360})
        self.assertEqual(len(data["examples"]), 8)
        self.assertEqual((data["mixed"][4]["held"], data["mixed"][4]["active"]), (1, []))
        self.assertEqual(data["ranges"][1][4]["pressed"], [False, True])
        self.assertEqual([row[0] for row in data["ownership"][4:6]], ["TouchEnd", "TouchBegin"])
        self.assertEqual({k: x["receipts"] for k, x in data["faults"].items()},
                         {"modifier": 0, "release_shift": 1, "opacity": 1, "capacity": 1,
                          "external": 1, "restored": 1, "nested": 2, "linked": 2,
                          "missing": 0, "repeated": 2})

    def test_single_native_slot(self):
        """原生旋钮与滑块共用一套借用流程，单路基准逐帧核对信号、越界路由和松手。"""
        rows = self.probe("slot_probe")["results"]
        self.assertEqual([(r["widget"], r["variant"]) for r in rows],
                         [(kind, i) for kind in ("QDial", "QSlider") for i in (0, 1)])
        for row in rows:
            counts = row["passed"]
            self.assertEqual((counts["orders"], counts["both"], counts["resumed"]), (250, 250, 55))
            self.assertEqual((counts["all"], counts["resumedCorrectly"]),
                             (250, 55) if row["widget"] == "QDial" else (0, 0))
            self.assertFalse(row["unblocked"]["checks"]["signals"])
            self.assertEqual(len(row["cancellations"]), 4)
        self.assertEqual(rows[1]["passed"]["outside"], 250)

    def test_native_slot_transaction(self):
        """第二路在按下、连续移动及松手尚未提交时取消，主端原作和历史均应保持。"""
        data = self.probe("slot_transaction_probe")
        self.assertEqual(data["passed"], dict.fromkeys(["normal", "later", "1", "2", "3", "4", "5"], 250))
        cases = {s["mode"]: s for s in data["samples"]}
        for case in ("conflict", "restored", "linked", "failed", "undo_conflict", "undo_linked"):
            self.assertTrue(cases[case]["trace"])

    def test_single_value_context(self):
        """同一个工具复用一份状态。主端保留原生按下，草稿和已提交作品独立核验。"""
        results = self.probe("single_context_probe")["results"]
        self.assertEqual(set(results), {"free", "grid"})
        for row in results.values():
            self.assertEqual(row["stats"], {"orders": 500, "cancel": 250, "commit": 250,
                                             "undo_after_later_user": 125})
            self.assertEqual(row["rejected"], ["undeclared", "scaled", "active", "duplicate"])
            for sample in row["samples"]:
                other = 1 - sample["primary"]
                self.assertEqual(sample["afterPeerUndo"][other], sample["afterBothUndo"][other])
                self.assertNotEqual(sample["afterPeerUndo"][1-other], sample["afterBothUndo"][1-other])
                self.assertEqual(len(sample["trace"]), 10)
                for f in sample["trace"]:
                    if f["draft"]:
                        self.assertEqual(f["work"][other], sample["afterBothUndo"][other])
            guards = row["guards"]
            self.assertEqual(guards["store"]["status"], "rolled_back")
            self.assertEqual(guards["after_commit"]["status"], "committed_unverified")
            self.assertTrue(guards["after_commit"]["unknown"])
            self.assertEqual(guards["interlock"]["status"], "busy")
            self.assertEqual(guards["peer_undo"]["status"], "conflict")
            self.assertEqual(guards["reuse"]["status"], "blocked")
            self.assertEqual(guards["takeover"]["versions"], [0, 1, 0])
            self.assertEqual(guards["aba"]["versions"], [0, 2, 0])

    def test_position_transaction(self):
        """在另一连接和独立读者可见前拦截触发器联动，预览期不持有事务。"""
        data = self.probe("position_store_probe")
        self.assertEqual(data["journal"], "wal")
        run = data["continuous"]
        self.assertEqual((run["threads"], run["frames"], run["previewSQL"]), (2, 72, []))
        self.assertEqual(run["afterUndo"][1], [72, 2, 1, 0])
        self.assertEqual([r["current"] for r in data["reused"]], ["conflict", "committed"])
        self.assertEqual(len(data["triggered"]), 7)
        for sample in data["triggered"]:
            self.assertEqual(sample["concurrentWrite"], "busy")
            self.assertEqual(sample["ownerRead"], sample["before"])
            self.assertEqual(sample["reader"], sample["before"])
            if sample["mode"] != "normal":
                self.assertEqual(sample["status"], "rolled_back")
                self.assertEqual(sample["after"], sample["before"])

    def test_handle_context(self):
        """两组偏移全交错，保持主端按住、继续和释放。松手不补一次移动。"""
        d = self.probe("handle_context_probe")
        self.assertEqual([x["variant"] for x in d["groups"]], [0, 1])
        for group in d["groups"]:
            self.assertEqual(group["passed"], dict(normal=250, both=250, resumed=55, cancel1=250,
                                                   cancel2=250, cancel3=250, cancel4=250))
        self.assertIn("fusion", {s["style"].lower() for s in d["styles"]})
        for style in d["styles"]:
            self.assertEqual(len({tuple(t["layout"]) for t in style["layouts"]}), 8)
            for t in style["layouts"]:
                self.assertEqual(t["native"], t["actual"])
                self.assertEqual(len(t["orders"]), 3)
        self.assertEqual(len(d["releases"]), 12)
        for t in d["releases"]:
            self.assertEqual(t["native"], t["projected"][-1]["value"])
        self.assertEqual(len(d["rejected"]), 20)
        self.assertEqual(d["rejected"]["covered"], "miss")

    def test_value_publication(self):
        """无原生事务时区分完整发布、冲突、同步联动和范围外副作用。"""
        d = self.probe("value_publication_probe")
        run = d["continuous"]
        self.assertEqual((run["frames"], run["changes"], len(run["observations"])), (16, 20, 60))
        self.assertTrue(all(actual == stored for _, actual, stored in run["observations"]))
        self.assertEqual(d["nested"]["reentrant"][0][1], "busy")
        self.assertEqual(d["guards"]["noopNotifications"], 0)
        self.assertEqual(d["split"], [[43, 0], [43, 1]])
        self.assertEqual({c["case"]: c["status"] for c in d["links"]},
                         dict(overwrite="unknown", restore="unknown", undo="unknown", outside="committed"))
        self.assertEqual({c["case"]: c["status"] for c in d["conflicts"]},
                         dict(cancel="cancelled", change="conflict", restore="conflict",
                              undo_change="conflict", undo_restore="conflict"))
        self.assertEqual({c["case"]: c["status"] for c in d["invalidated"]},
                         dict(replace="blocked", resize="blocked", deleted="blocked"))

    def test_discovered_context(self):
        """校准决定工具路径，真实映射约束作品身份。普通原生行和单记录分别验收。"""
        d = self.probe("discovered_context_probe")
        self.assertEqual(d["calibrated"], 2)
        self.assertGreaterEqual(d["reused"], 1498)
        for name, route, checks in (("QDial", "borrow", [4, 4, None]), ("QSlider", "style", [4, 0, 4])):
            run = d["matrix"][name]
            self.assertEqual(run["counts"], {"publish": 250, route: 500, "cancel": 250, "original_frames": 2500,
                                             "original_commit": 125, "original_cancel": 125})
            self.assertEqual(len(run["samples"]), 4)
            for s in run["samples"]:
                self.assertEqual(s["finding"], dict(checks=checks, route=route, reason="candidate"))
                self.assertEqual(len(s["trace"]), 10)
                primary, secondary = s["primary"], s["secondary"]
                self.assertEqual(s["afterPeerUndo"][0][secondary], 700)
                self.assertEqual(s["afterPeerUndo"][0][primary], s["trace"][-1]["owner"][0])
                self.assertEqual(s["final"][0][primary], 250)
                self.assertEqual(s["final"][1][secondary], 0 if s["cancel"] else 2)
        self.assertEqual(d["guards"], dict(readonly="no_ticket", wrong="scope", same="scope",
                         changed_back="blocked", proxy="mapping", late_proxy="blocked", range="blocked",
                         unmapped="mapping", tracking="unsupported", noisy="uncertain", blocked="blocked",
                         callback="committed", overlap="blocked", outside="blocked", cancel="blocked",
                         undo="conflict", borrowing="permission"))
        self.assertEqual(d["editors"], dict(view="mapping", proxy_view="mapping", unowned="mapping",
                                           late_view="blocked", late_unowned="blocked"))
        self.assertEqual(d["revoked"], dict(close=0, cancel=0, change=0))
        self.assertEqual(d["originals"], dict(stale="stale", pending="blocked", undo="blocked",
                                             conflict="conflict", silent="blocked"))

    def test_repeat_context(self):
        """原生重复由 Qt 定时器推动。核对动作、值、暂停、恢复和取消，不规定调度次数。"""
        d = self.probe("repeat_context_probe")
        self.assertIn("Fusion", d["styles"])
        for group in d["styles"].values():
            self.assertEqual(len({(t["vertical"], t["part"]) for t in group}), 10)
            for t in group:
                self.assertEqual(t["observed"], t["native"])
        self.assertEqual({h["paused"] for h in d["holds"]}, {"A", "B"})
        for h in d["holds"]:
            for key in ("owner", "peer"):
                self.assertTrue(h[key]["timers"])
                self.assertEqual(len(h[key]["actions"]), len(h[key]["values"]))
            self.assertEqual(h["published"][0], h["owner"]["values"][-1])
            self.assertEqual(h["published"][1], 700 if h["cancel"] else h["peer"]["values"][-1])
        self.assertEqual(d["stale"]["reason"], "stale")
        self.assertEqual(d["stale"]["delivered"][-1]["actionIndex"], len(d["stale"]["actions"]))

    def test_form_context(self):
        """无定制宿主的属性写入。隔离长按、应用过滤器、旧票接管与工具进程丢失。"""
        d = self.probe("form_context_probe")
        names = ("QSlider", "QDial", "QScrollBar")
        self.assertEqual({(x["owner"], x["peer"]) for x in d["matrix"]}, {(a, b) for a in names for b in names})
        for x in d["matrix"]:
            self.assertEqual(x["counts"], dict(publish=125, cancel=125) if x["owner"] == x["peer"]
                             else dict(publish=13, cancel=12))
            for s in x["examples"]:
                trace = s["trace"]
                self.assertEqual("".join(f["side"] for f in trace), s["order"])
                released = next(i for i, f in enumerate(trace) if f["side"] == "b" and f["phase"] == "up")
                self.assertTrue(all(f["published"] == 829 for f in trace[:released]))
                self.assertEqual(trace[-1]["published"] == 829, s["cancel"])
        self.assertEqual(d["guards"], dict(listener="listener", late="listener", replaced="detached",
                         after="listener", mapper="mapped", source="model", size="unsupported", blocked="active", cover="stale",
                         property="stale", restore="interrupted", cancel="cancelled", missing="miss", other="miss",
                         authority="refused", user="interrupted", repeat="active"))
        self.assertTrue(d["disposed"])
        self.assertEqual(d["loss"], "lost")
        h = d["hold"]
        self.assertTrue(h["continued"] and h["released"] and h["published"] > h["paused"] > h["first"][1])
        self.assertEqual(h["restored"], 829)
        self.assertEqual([row["first"] for row in d["takeover"]], [True, False])
        for row in d["takeover"]:
            self.assertEqual((row["action"], row["held"], row["leaked"]), ("blocked", [829, 829, True], 0))

    def test_binding_inventory(self):
        """独立发现无父级模型和代理，销毁后重扫，不把缺少包装当作不存在。"""
        d = self.probe("binding_inventory_probe")
        self.assertEqual(d["relations"]["direct"]["source"], [0, 0])
        self.assertEqual(d["relations"]["transposed"]["source"], [2, 1])
        self.assertEqual(d["relations"]["notices"], [0]*6)
        self.assertEqual(d["lifetime"]["reattachments"], 64)
        self.assertTrue(all(d["affinity"].values()))
        self.assertEqual([v[1] for v in d["limits"]], [False, True, True, True])
        self.assertEqual((d["nativeOnly"]["modelsBefore"], d["nativeOnly"]["modelsAfter"]), (0, 1))
        self.assertEqual((d["views"]["sourceTrees"], d["views"]["proxyTables"]), (2, 1))
        self.assertEqual(d["views"]["widgets"].count("QHeaderView"), 4)
        self.assertTrue(all(v["incomplete"] and not v["duringScan"] for v in d["combos"]))
        self.assertEqual(d["unknownUsers"], dict(incomplete=True, calls=[]))

    def test_async_tool(self):
        """按需复用工具，允许取消已投递的松手。指标只实测，不写机器相关的耗时阈值。"""
        d = self.probe("async_tool_probe")
        speed, race, failure = d["latency"], d["races"], d["failures"]
        self.assertGreater(speed["coldTicks"], 0)
        self.assertEqual(speed["merged"], 1999)
        self.assertEqual(speed["coldOwner"][-1], [373, 373, False])
        self.assertEqual(race["cancelled"], ["down", "cancelled"])
        self.assertEqual(race["preempted"][-1], "preempted")
        self.assertGreaterEqual(race["stats"]["late"], 1)
        self.assertEqual(race["overflow"], ["overflow"])
        self.assertEqual(failure["noNotification"][-1], "timeout")
        self.assertEqual(failure["exit"][-1], "lost")
        self.assertEqual(failure["nextGesture"], ["down", "up"])
        self.assertEqual(d["hold"]["events"].count("move"), 4)
        for section in (speed, race, failure, d["hold"]):
            self.assertEqual(section["stats"]["starts"], section["stats"]["exits"])

    def test_cell_gesture(self):
        """单元格、文件、视图与主端输入分别核验。对照位置和表结构变化、旧票和在编内容。"""
        d = self.probe("cell_gesture_probe")
        self.assertEqual(d["original"], dict(attribute="mapped", written=[814, 814],
                                             refreshed=[814, 814], undone=[700, 700]))
        self.assertEqual(d["disposed"], 2)
        self.assertEqual(len(d["matrix"]), 72)
        self.assertEqual(d["stats"]["starts"], d["stats"]["exits"])
        for item in d["matrix"]:
            col = 1 + item["variant"]
            self.assertEqual(item["mapping"][-1], [0, col])
            if item["vertical"]:
                self.assertEqual(item["mapping"][0], [col, 2])
            start, end, undo, last = item["trace"]
            self.assertEqual(start["peer"], 700)
            self.assertEqual(end["peer"], end["rows"][0][col])
            self.assertEqual(end["peer"] == 700, item["status"] == "cancelled")
            for sample in (start, end, undo):
                self.assertTrue(sample["user"][2])
                self.assertEqual(sample["rows"][1][1], sample["user"][0])
            self.assertEqual(undo["rows"][0], [7, 700, 700])
            self.assertEqual(last["user"], [last["rows"][1][1], last["rows"][1][1], False])
        self.assertEqual(d["guards"], dict(
            same_value="scope", same_table="shared_table", alias="table_name", temp="namespace",
            read_only="read_only", trigger="schema_effect", pending_model="model_pending", hook="update_hook",
            sibling="coupled", wrong="scope", proxy="other_proxy", owner="coupled", late_view="view",
            rebind="interrupted", listener="listener", takeover="interrupted", aba="interrupted",
            queued_cancel="cancelled", lock="store_unavailable", changed="external_change",
            sql_undo="external_change", late_alias="shared_table", unknown_source="ambiguous",
            undo="interrupted", owner_draft="coupled"))

    def test_row_revision(self):
        """用户改变同记录其它字段或其它行时可继续，接管和无法核对的历史不能写入和撤回。"""
        d = self.probe("row_revision_probe")
        self.assertEqual(d["stale"], "source_stale")
        self.assertEqual(len(d["matrix"]), 18)
        for case in d["matrix"]:
            col = 1+case["variant"]
            trace = case["trace"]
            self.assertEqual(len(trace), 12)
            self.assertTrue(all(row[0][col] == 700 for row in trace[:6]))
            self.assertNotEqual(trace[6][0][col], 700)
            self.assertTrue(all(row[0][col] == trace[6][0][col] for row in trace[6:10]))
            self.assertEqual(trace[-2], trace[-1])
            self.assertEqual(trace[-1][0][col], 700)
            self.assertEqual(trace[-1][0][3-col], 884)
            self.assertEqual(trace[-1][1:], [[38, 211, 670], [95, 783, 103]])
        self.assertEqual(len(d["conflicts"]), 2)
        self.assertEqual(d["rollback"], dict(off="journal_unsafe", memory="journal_unsafe",
                                             delete="write_rejected", wal="write_rejected",
                                             ignore_check="constraints_disabled"))
        for results in d["conflicts"]:
            self.assertEqual(len(results), 14)
            self.assertEqual(results["reopen"], "external_change")
            self.assertEqual(results["during_edit"], "update_hook")
            self.assertEqual(results["during_update"], "update_hook")
            self.assertEqual(results["takeover"], "interrupted")
            self.assertTrue(all(results[k] == "external_change"
                                for k in ("external_aba", "hidden", "muted", "rollback")))
        self.assertEqual(d["stats"]["starts"], d["stats"]["exits"])

    def test_fractional_scale(self):
        """缩放下重建控件及场景，避免只验证固定的像素坐标。"""
        self.assertEqual(self.probe("quick_probe", "1.5")["independent"]["passed"], 64)
        self.assertEqual(self.probe("widgets_probe", "1.5")["dual"], 32)
        self.assertEqual(self.probe("quick_ownership", "1.5")["orders"]["passed"], 250)
