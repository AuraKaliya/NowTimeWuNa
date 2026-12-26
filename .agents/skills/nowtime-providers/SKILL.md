---
name: nowtime-providers
description: 维护 NowTime 的对话模型预设、Chat Completions 适配、流式回复、短期画面理解、指令改向、条件提醒、密钥边界与中断处理，排查模型无法连接或分段异常。语音合成及桌面动作实现另查对应技能。
---

# NowTime 模型适配

## 接入和切换

- 从 `nowtime/adapters/models/compatible.py` 的 `Provider` 和 `PRESETS` 开始。兼容服务先走现有基础地址和模型 ID 配置，无需为相同协议复制适配器。基础地址保留厂商要求的 `/v1` 等前缀，代码只补一次 `/chat/completions`。仅允许环回地址使用 HTTP。
- 仅保存环境变量名，在发请求前解析密钥。官方变量与 HTTPS 主机和端口绑定，代理服务另设变量，拒绝跟随重定向。切换服务后隔离旧历史、截图与在途回复。新增预设先核实厂商模型列表、协议、图片能力及特有参数，扩充主机绑定和离线测试。
- `vision` 仅表示模型能看图。发送截图还要取得桌面操作界面的单独授权。文字请求直接使用字符串内容。DeepSeek Flash 可用 `image_url` 传入 JPEG 数据 URI，不能将此能力推断给其他同厂模型。
- 仅 DeepSeek 官方请求关闭默认思考以减少等待。核对 [DeepSeek 接口](https://api-docs.deepseek.com/api/create-chat-completion/)、[视觉输入](https://api-docs.deepseek.com/guides/vision/) 和 [Ollama 兼容接口](https://docs.ollama.com/openai) 后再变更请求字段。

## 流与中断

在工作线程迭代 `stream(provider, messages, cancel)`。每轮分配全新 Event。切换模型、停止或用户打断时置位，丢弃迟到的片段。安静的网络连接也要能被打断。界面及语音仅处理公开的 assistant 内容，忽略内部字段和 usage 块。桌面动作只能在收到完整回复且本轮仍有效时解析，再交由确认界面。断流、截断、错误和取消的片段不能执行。

## 实时观察、改向与提醒

- 在 `nowtime/application/conversation/turns.py` 的 `live` 消费控制器传入的 `watch.Frame`。传入新鲜帧、历史的不可变副本和本轮的 Event。短期帧和共享对话在退出或切换范围时清空，不进入普通聊天。观察服务与输入执行器互相独立。
- `chat` 只走对话流。首段有足够内容及自然停顿就能播报，不等整轮结束。`act` 只接受单窗快照，沿用单步计划校验。用 `turns.context` 保留近期用户话语、问答与实际执行步骤，最新改口优先。取消过时提案，操作编号和坐标只能来自当前快照。控制器真正确认后再用 `turns.narrate` 给出短反馈。
- `nowtime/application/conversation/awareness.py` 过滤当前版本、重复内容、不同来源和未变化的画面。最多附三帧旧文字摘要。经用户开启视觉后，前后对比和提醒可额外附一张上一状态的缩略图，动作只发当前画面。长时间静止后要传入最后一次不同的基准，否则可能将编译结束误判为首帧。
- `alert` 请求独立于聊天历史。非空 `question` 只表示观察条件，空值表示只提醒显著事件。仅接受单个 `{"notice":"短句或空串"}`，丢弃意外动作、链接和重复提醒。控制器收到空串时只释放本轮状态，不显示也不朗读。新提问应优先取消后台提醒。
- 用 `build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_awareness.py -v` 跑合成画面回归，再运行 `test_session.py`。两者不截屏、不执行输入、不使用真实服务。用断言核对首段已经入队时模型仍未输出最后一段，以及取消时不会发出迟到的提醒或提案。

## 验证

从项目根目录运行 `build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_providers.py -v`。离线测试用独立 HTTP 传输替身，覆盖 UTF-8 跨包、停滞取消、视觉开关、无效密钥目标、错误脱敏和非流式回退。修改请求格式后检查传输层接收到的真实请求体。

经授权测试真实 DeepSeek 时，仅为本次测试进程设置 `NOWTIME_LIVE_DEEPSEEK=1` 后运行同一条命令。额外测试只发一次固定问候，失败时先检查环境变量是否存在、HTTP 状态和模型 ID。不要打印密钥、原始响应、对话或截图。根据实测问题补回归用例，并同步修订对应步骤。
- 复测受限在线规划与核验的短暂服务中断时，先运行 `tests.providers.test_providers` 和 `tests.actions.test_online_planner` 的离线用例。区分零回复、已返回片段、限流、鉴权失败、取消及目标替换。核对补发前重新验证原话和来源，仅当前零回复的短暂故障可重试一次。复核发生异常仍须保留已提交记录，禁止重放桌面动作。

## 千问原生音视频

- 先核对 [WebSocket 接入](https://www.alibabacloud.com/help/en/model-studio/omni-realtime-websocket-access)、[客户端事件](https://www.alibabacloud.com/help/en/model-studio/client-events)、[服务端事件](https://www.alibabacloud.com/help/en/model-studio/server-events) 和 [Go SDK 的 SendText](https://help.aliyun.com/zh/model-studio/omni-realtime-go-sdk)。`nowtime/adapters/models/live/protocol.py` 负责官方目标域名、地域和环境变量。千问 3.8 需要业务空间 ID。密钥只能放在握手 Authorization 请求头，不能放进 URL、日志或会话配置。
- `nowtime/adapters/models/live/qwen.py` 的 QwenCodec 只处理协议。每次连接新建实例，收到 session.created 才发 session.update，收到 session.updated 才开放媒体流。3.8 优先在 audio.output.voice 指定音色，3.5 使用 session.voice。只向模型暴露当前授权范围对应的函数，不提供服务器端 MCP 或搜索工具。
- 音频为单声道 16 位 PCM，输入 16 kHz，输出 24 kHz。先发音频包，再发 JPEG。无音频时只暂存最新画面，Base64 编码后上限 256 KB。服务端 VAD 处理输入边界，字幕仅供显示和本地停止命令判断。稳定 text 为累积前缀，stash 可修订。completed 无新字也必须发送 heard_end。
- 插话时取消正在生成的回复，保留承载新话语的音频缓冲区。丢弃旧 response_id、过期的工具结果和重复事件。函数调用的参数增量不触发动作。只接收完整参数并校验调用标识、工具名称和 JSON 结构，再进入应用层的窗口审核。工具结果通过 function_call_output 回传，所有调用都有结果且父轮结束后才发一次 response.create。
- 离线运行 `build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_qwen_live.py -v`，核验握手、音视频并行、打断后迟到包、工具回填、文本改口和字幕边界。不能以协议样本验证代替厂商联网实测。

## DeepSeek 屏幕语音协作

- 用 [DeepSeek 图像理解](https://api-docs.deepseek.com/zh-cn/guides/vision/)、[工具调用](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/) 和 [流式响应字段](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 复核协议。`nowtime/adapters/models/tool_calls.py` 中的 `run` 每次只处理一个已授权的当前画面和一条最新意图。Flash 使用普通 Chat Completions 流，关闭思考以缩短等待。使用当前画面、有限的变化摘要、已完成步骤和中断说明，不传入整段视频。语音识别和播报分别由其他组件负责。
- 只读屏幕、普通聊天不提供工具。仅选定单窗并授权操作时声明 `act_window`。当前请求直接绑定本次快照，所以动作参数中不含原生会话的 ticket。未授权截图时不声明坐标和拖动、滚动参数。每一步完成后重新采集并提供执行记录。用户说话、改口或结束共享时废弃旧请求。
- 将公开 content 增量立即送入 chunk。工具参数、reasoning_content 和 usage 永远不进入朗读。即使前段已有口语，结尾也可能出现函数调用。对单个调用按 index 拼接 arguments，核对首片标识和工具名。解析前要求 tool_calls 完成原因和 SSE 结束标记。多调用、重复键、截断、隐藏字段异常或取消不得进入审批。使用 desktop.describe 校验后才交付 turns.Plan，直接执行仍归桌面控制器。
- 在项目根目录运行 `build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_deep_model.py -v`。使用模拟传输，覆盖字节拆分、文本和函数并流、同源画面、重复动作、旧回复和网络中断。真实联网验收需另行获准，仅使用受控样本。

