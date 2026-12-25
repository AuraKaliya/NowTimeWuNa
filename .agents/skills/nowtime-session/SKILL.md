---
name: nowtime-session
description: 修改 NowTime 对话面板、语音打断、任务编排、模型切换或窗口审核生命周期时使用，重点验证跨线程事件不会污染下一轮。
---

- 从 nowtime/ui/controller.py 跟到 nowtime/application/api.py 和 coordination.py。命令与视图共用会话状态，主线程更新代次和待批准对象，后台工作只发送消息。按下确认按钮后切换提议，再松开不能批准新动作。动作提交与退出另看 application/actions/execution.py。开始新轮、打断和解除共享都要让旧消息失效，检查正在排队的朗读也会被清空。合成阶段以 Voice.pending 为准。红色停止键独立发 interrupt，不得读取或发送输入框草稿。
- 普通聊天和只读共享支持流式显示及分句朗读。共享的对话、控件摘要与操作记录只属于该会话。实时模式允许朗读回答和本地简短动作提示，禁止把原始 JSON、拟输入文字或截图直接放入朗读队列。修改实时调度时同时使用 [nowtime-realtime](../nowtime-realtime/SKILL.md)。
- 用户选择范围后，单次操作在任务结束时停止共享。实时模式下，一次确认只执行当前有效提议。点击「取消」、按停止键或在输入框改口时保留共享。点击「结束」、按 Esc、收起、切换服务或退出时清理共享和音频。不要把输入框清空引发的 textChanged 当成新指令。
- 使用麦克风开启代次丢弃过时字幕。可能存在窗口动作时，检测到插话应在 Qt 处理事件前设置取消信号。纯朗读可按 [DeepSeek 双工](../nowtime-deepseek/SKILL.md) 在判断语义时短暂降音。关闭麦克风紧跟发声时仍需使本轮结束，不能仅丢弃未送达的发声事件。
- 首页、更多菜单和托盘入口要保持功能一致。测试缩放后对话框标题、滚动区、确认按钮可达。切换共享范围恢复只读并清除跟随。自主模式默认显示桌面虚拟鼠标，更多、托盘和共享进度行共用菜单，可切换预览或隐藏。显示选择仅修改 pointer_mode。暂停、收起和结束时清除悬浮层，恢复新帧时检查指针状态与当前任务。详见 [后台操作](../nowtime-background/SKILL.md)。
- 下拉框用 `tests/session/flows/panel_preview.py` 在 Fusion 样式下实际展开。用超长标题、同名弹窗和多档缩放检查弹层边界、整行高度和滚动，单看 `maxVisibleItems` 无法发现菜单撑满屏幕。刷新使分类条增减或清空无结果搜索时，复查首帧布局。筛选和 Esc 保留原选择，点选或回车后才切换到原始窗口身份。
- 审核卡片在高 DPI 上按设备像素比输出。按控件定位时从原始客户区坐标映射到 JPEG，裁出局部并标记控件边框。拖动和坐标操作保留整张缩略图和轨迹。验证 build/live-review.png 与 build/review.png 的标记未被布局截去。
- 更换模型服务时清空旧聊天输入上下文，单独保存非敏感偏好。收起窗口时关闭麦克风；退出使用 QApplication.exit 后释放 GL 和语音线程。QApplication.quit 可能被面板的 closeEvent 拦住。
- 在 tests 的受控桌面测试中覆盖语音事件、连续长文本、旧回复、重复点击确认与关闭。仅在独立测试窗操作。运行 tests/session/flows/acceptance.py 默认禁用 HTTP、清空测试进程密钥并替换 providers.stream。避免提前导入函数别名导致替身失效，断言底层 transport 零调用。真实网络测试使用固定问候或受控假窗口。发现竞态时先保留能复现的事件顺序，再更新相关技能。

在 `tests/apps/flows/real_picker.py` 验证独立浏览器按钮、欢迎页动作、共享控件文字选项和刷新后权限重置。默认仅显示自建窗口。Qt 等待后台任务时使用 `processEvents()` 配合短暂的 `sleep()`，避免连续 `QTest.qWait()` 阻塞 Python 工作线程。关闭程序回收独立浏览器。多应用流程见 [多应用技能](../nowtime-apps/SKILL.md)。
