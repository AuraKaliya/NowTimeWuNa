"""离线检查安装脚本和程序对本机路径的解释是否一致。"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nowtime.paths import ROOT, load_paths


class PathTests(unittest.TestCase):
    def setUp(self):
        """用临时项目测试默认路径和本机配置，不修改用户的数据。"""
        project = self.enterContext(tempfile.TemporaryDirectory())
        self.project = Path(project).resolve()
        (self.project / "data").mkdir()
        self.config = self.project / "data" / "paths.json"
        shutil.copy(ROOT / "paths.default.json", self.project)

    def install_paths(self):
        """从另一个工作目录调用安装脚本实际使用的路径函数。"""
        command = (
            "$ErrorActionPreference = 'Stop'; "
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            ". $env:NOWTIME_PATHS_SCRIPT; "
            "Get-NowTimePaths $env:NOWTIME_TEST_PROJECT | ConvertTo-Json -Compress"
        )
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            env={
                **os.environ,
                "NOWTIME_PATHS_SCRIPT": str(ROOT / "tools" / "paths.ps1"),
                "NOWTIME_TEST_PROJECT": str(self.project),
            },
            cwd=self.project / "data",
            capture_output=True,
            check=True,
            encoding="utf-8-sig",
            timeout=15,
        )
        paths = json.loads(result.stdout)
        return Path(paths["ModelRoot"]), Path(paths["LibraryRoot"])

    def test_defaults(self):
        """没有本机配置时，资源跟随项目目录。"""
        expected = self.project / "models", self.project / "build"
        self.assertEqual(load_paths(self.project), expected)
        self.assertEqual(self.install_paths(), expected)

    def test_local_paths(self):
        """验证带空格、中文、相对路径和带 BOM 的本机配置。"""
        models, libraries = self.project / "共享 模型", self.project / "外部库"
        self.config.write_text(
            json.dumps({"model_root": "共享 模型", "library_root": str(libraries)}, ensure_ascii=False),
            encoding="utf-8-sig",
        )
        self.assertEqual(load_paths(self.project), (models, libraries))
        self.assertEqual(self.install_paths(), (models, libraries))

    def test_invalid_config(self):
        """本机配置不完整时拒绝写入默认目录。"""
        self.config.write_text('{"model_root":"models","library_root":""}', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_paths(self.project)
        with self.assertRaises(subprocess.CalledProcessError):
            self.install_paths()

    def test_vision_files(self):
        """运行库和两份视觉权重必须分别从配置的目录加载。"""
        from nowtime.adapters.vision import local_vision

        models, libraries = load_paths(self.project)
        exe, model, projection, *dlls = local_vision._paths(libraries, models)
        self.assertTrue(all(f.is_relative_to(libraries) for f in [exe, *dlls]))
        self.assertTrue(all(f.is_relative_to(models) for f in [model, projection]))
        for file in (exe, model, projection, *dlls):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        self.assertTrue(local_vision.available(libraries, models))
        self.assertFalse(local_vision.available(libraries, libraries))

    def test_ocr_runtime_directories(self):
        """验证手动提供的共用目录和两个独立的 NVIDIA 安装目录。"""
        from nowtime.adapters.vision.ocr import gpu_ocr

        cuda, cudnn = self.project / "cuda", self.project / "cudnn"
        cuda.mkdir()
        cudnn.mkdir()
        (cuda / "cudart64_13.dll").touch()
        (cudnn / "cudnn64_9.dll").touch()
        for stage in ("det", "rec"):
            (self.project / f"PP-OCRv6_{stage}_small.onnx").touch()

        config = self.project / "ocr-cuda-dir.txt"
        with patch.multiple(gpu_ocr, _DLL_FILE=config, _PYTHON=Path(__file__), _MODELS=self.project):
            config.write_text(f"{cuda}\n{cudnn}\n", encoding="utf-8")
            self.assertEqual(gpu_ocr._runtime(), (cuda, cudnn))
            config.write_text(str(cuda), encoding="utf-8")
            self.assertFalse(gpu_ocr.available())
            (cuda / "cudnn64_9.dll").touch()
            self.assertEqual(gpu_ocr._runtime(), (cuda, cuda))

    def test_asr_override(self):
        """显式指定的识别模型优先于随项目提供的模型和统一模型目录。"""
        from nowtime.adapters.audio import voice

        with patch.object(voice, "ROOT", self.project), patch.object(voice, "MODEL_ROOT", self.project):
            with patch.dict(os.environ, NOWTIME_ASR_MODEL=""):
                self.assertEqual(voice.model_path(), self.project / "SherpaOnnx" / voice.MODEL_NAME)
                bundled = self.project / "assets" / voice.MODEL_NAME
                bundled.mkdir(parents=True)
                self.assertEqual(voice.model_path(), bundled)
                os.environ["NOWTIME_ASR_MODEL"] = str(self.project / "custom")
                self.assertEqual(voice.model_path(), self.project / "custom")
