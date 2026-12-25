# 本地 GPU 文字定位

这条可选路径只处理已经授权共享且经过遮罩的 JPEG。它读取屏幕文字的位置，为用户指出标签。它无法确认控件能否点击、复选框是否已勾选，也无权提交桌面操作。只共享控件文字时不要创建 OCR 窗口任务。

## 安装和检查

先按项目 [README](../README.md) 用 `Setup.ps1` 准备主环境。随后在项目根目录执行以下命令。

```powershell
.\tools\install_ocr.ps1
```

默认按 [GPU 依赖清单](../requirements-ocr-cuda.txt) 在 OCR 独立环境中安装 CUDA 13.0 和 cuDNN 9。若本机已有包含所需 DLL 的单个目录，可传入 `-CudaLibrary <目录>` 复用。安装脚本将通过自检的运行库目录记录到本工作树的 `build\ocr-cuda-dir.txt`，仅对 OCR 子进程配置 DLL 路径，主进程的语音识别环境保持不变。依赖版本见 [ONNX Runtime 的 CUDA 兼容说明](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)。

脚本按[本机目录配置](../README.md#模型和三方库目录) 准备 `build\ocr-venv` 指向的 GPU 专用环境，将模型装到模型根目录下的 `NowTimeOCR\PP-OCRv6-small-3.10.1`。从 [RapidOCR 3.10.1 的 PyPI 安装包](https://pypi.org/project/rapidocr/3.10.1/) 提取两份经 SHA-256 校验的 ONNX 权重，不安装 RapidOCR 本身。模型源自 [PaddleOCR PP-OCRv6](https://www.paddleocr.ai/latest/en/version3.x/algorithm/PP-OCRv6/PP-OCRv6.html)，权利归百度及相关 PaddleOCR 权利人，按 [RapidOCR 模型许可与来源说明](https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md) 使用 Apache-2.0。仓库不包含权重、安装包和 GPU 运行库。

安装结束自动运行两项检查。第一项在合成图上检查检测和识别卷积实际由 CUDA 执行。第二项让完整子进程读取 11 张动态生成的中英文图片，检查文字、位置、图片更新、退出和耗时。重新运行这些检查无需联网。

```powershell
.\build\ocr-venv\Scripts\python.exe -I -B -X utf8 .\tools\diagnostics\verify_ocr.py
$env:NOWTIME_OCR_TEST = '1'
try {
    .\build\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -t . -p 'test_gpu_ocr*.py' -v
} finally {
    Remove-Item Env:NOWTIME_OCR_TEST
}
```

## 运行边界

- 一个授权范围对应一个 `Worker`。首次提交图像才启动隐藏的 CUDA 子进程。预热时只保留最新帧，不阻塞 UI。首次 CUDA 编译和加载可能持续数秒。
- 通过本地标准输入输出管道交换 JPEG 和短文本框。OCR 子进程不接收云服务密钥或窗口标题，没有网络接口。运行过程不在磁盘保存图片、转写或识别结果。
- 完全相同的画面与窗口身份可复用已有结果。变化后重新检测全图，用前一帧相同像素的文字裁片缓存减少重复识别。检测输入保持宽高比并补边到 1280×1024，最多识别 96 个水平文本区域。倾斜、竖排、超长文字、小图标附近的文字或密集小字可能遗漏。
- 返回位置是相对整张图的左、上、右、下边界，各按 0 至 1000 归一化。复选框符号可能被读成文字，`Line.label` 仅供标记匹配，禁止由此判断勾选状态或执行写入。
- 主线程拉取与当前帧完全匹配的结果。切换范围时调用 `close()` 并在退出阶段 `wait_closed()`。启动失败、超时、缺少 GPU 或模型校验失败时停止该会话的 OCR，不静默切换到 CPU。
