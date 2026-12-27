"""仅由离线验证程序在 Blender 出厂场景中运行，不打开工程或个人配置。"""

import os
import runpy
import sys
from pathlib import Path


def main():
    """用主线程操作真正的 Blender 视口，只有测试窗口身份被替换。"""
    import bpy

    assert bpy.app.background and "--factory-startup" in sys.argv and not bpy.data.filepath
    addon = runpy.run_path(str(Path(__file__).resolve().parents[3] /
                               "nowtime/adapters/apps/blender/nowtime_blender.py"))
    addon["register"]()
    w = bpy.context.window_manager.windows[0]
    a = next(area for area in w.screen.areas if area.type == "VIEW_3D")
    obj = w.view_layer.objects.active
    overlay = a.spaces.active.overlay
    initial = overlay.show_stats
    assert not initial and overlay.show_overlays
    slot = os.getpid() + 410000
    view = addon["Viewport"](w, a, slot, True)
    globals_ = view.apply.__globals__
    globals_["_active"] = lambda: 1
    globals_["_belongs"] = lambda hwnd: hwnd == slot
    # 无头宿主没有 Windows GUI 线程。替换路由采集，保留插件本身的接管判断。
    native = globals_["_api"]

    def routing(_, ref):
        """模拟固定参照窗及测试脚本明确改变的前台。"""
        ref._obj.active = globals_["_active"]()
        return True

    globals_["_api"] = lambda dll, name, *args: routing if name == "GetGUIThreadInfo" else native(dll, name, *args)
    try:
        view.tick()
        print("FIXTURE ready", flush=True)
        for line in sys.stdin:
            instruction = line.strip()
            if instruction == "end":
                break
            if instruction == "change":
                # 模拟先于乌娜到达的用户更改，随后旧命令不得覆盖。
                overlay.show_stats = not overlay.show_stats
            if instruction == "takeover":
                globals_["_active"] = lambda: slot
            if instruction == "release":
                globals_["_active"] = lambda: 1
            if instruction == "readonly":
                view.writable = False
            if instruction == "edit":
                bpy.ops.object.mode_set(mode="EDIT")
            if instruction == "object":
                bpy.ops.object.mode_set(mode="OBJECT")
            if instruction == "check":
                view.close()
                view = addon["Viewport"](w, a, slot, False, render_check=True)
                globals_["_active"] = lambda: slot
                bpy.ops.object.mode_set(mode="EDIT")
            if instruction == "adjust":
                w.scene.camera = None
                w.scene.frame_start = 4
                w.scene.frame_end = 13
                w.scene.frame_step = 2
                w.scene.render.resolution_percentage = 50
            if instruction == "model":
                view.close()
                bpy.ops.object.mode_set(mode="OBJECT")
                view = addon["Viewport"](w, a, slot, False, modeling=True)
                globals_["_host"] = view
            if instruction in ("study", "linked", "array"):
                if instruction == "linked":
                    peers = [obj.copy() for _ in range(4)]
                    for i, peer in enumerate(peers, 1):
                        w.scene.collection.objects.link(peer)
                        peer.location.x = 4 * i
                    w.view_layer.update()
                    for peer in peers:
                        peer.select_set(False)
                if instruction == "array":
                    for peer in peers:
                        peer.data = peer.data.copy()
                    obj.modifiers.new("测试阵列", "ARRAY").count = 5
                    w.view_layer.update()
                with bpy.context.temp_override(window=w, area=a):
                    assert "FINISHED" in bpy.ops.nowtime.study_mesh()
            if instruction == "deselect":
                obj.select_set(False)
            if instruction == "example":
                with bpy.context.temp_override(window=w,area=a):
                    assert "FINISHED" in bpy.ops.nowtime.share_example()
                globals_["_active"] = lambda: 1
            view.tick()
            if instruction == "verify-example":
                assert len(w.scene.objects) == 4 and view.verify_mesh()
                assert addon["example_geometry"](obj)["size"] == 2 and obj.select_get()
                assert addon["example_geometry"](view.last_mesh[0])["size"] == 4
                assert not bpy.data.filepath
            assert w.view_layer.objects.active == obj
            if view.render_check:
                assert obj.mode == "EDIT" and overlay.show_stats and not bpy.data.filepath
            print("FIXTURE", int(overlay.show_stats), view.revision, flush=True)
    finally:
        globals_["_host"] = None
        view.close()
        addon["unregister"]()
    print("FIXTURE closed", flush=True)


if __name__ == "__main__":
    main()
