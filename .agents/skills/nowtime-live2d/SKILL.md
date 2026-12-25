---
name: nowtime-live2d
description: 修改 NowTime 的透明桌宠、Cubism 模型、交互动画或 DPI 渲染时使用。普通对话与屏幕动作逻辑另见各自技能。
---

- 先确认模型文件、动作组与参数实际存在。乌娜是 16:9 的 WhiteSun 副本，角色在中央，默认隐藏背景、画框和外围玻璃。仅在需要重新导入同版原始资源时运行 tools/assets/prepare_wuna.py，保留 SHA256 校验和独立输出。其他模型不要复用此图层编号。
- 在 Qt 的 OpenGL 上下文中创建和销毁 Model。按时间差推进动作，先 Update，再叠加光标视线、说话或触摸反应，然后 Draw，避免参数被当帧动作覆盖。切换模型前后检查旧资源是否释放。
- 乌娜没有 ParamMouthOpenY，使用 ArtMeshFace 的 381、382、414 三个顶点投影定位嘴角，在模型绘制之后绘制开合形状，联动 ParamHead、ParamLotusHeat 和 ParamLPalm。更换原始资源要重新标定三角形，不要沿用旧索引。对支持 ParamMouthOpenY 的模型用音量包络，静音或打断后复位。保留原有眨眼曲线。
- 检查透明像素与模型可见范围，验证缩放、拖动与 125% DPI，取两帧检查待机动画确实变化。透明像素不保证穿透，请验证原生窗口轮廓，不能将 GPU 帧缓冲上的 alpha 等同于 Windows 命中测试。测试只抓取应用自身 framebuffer，不截取用户桌面。发现特定绑定或驱动问题时给相应回归测试补上条件。
