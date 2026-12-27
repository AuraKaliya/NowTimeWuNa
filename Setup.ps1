[CmdletBinding()]
param([string]$Python)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'tools\paths.ps1')
$paths = Get-NowTimePaths

# 检查解释器是否符合主程序与原生扩展要求。
function Test-NowTimePython([string]$Executable) {
    if (-not $Executable -or -not (Test-Path -LiteralPath $Executable -PathType Leaf)) {
        return $false
    }
    try {
        & $Executable -I -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) and sys.maxsize > 2**32 else 1)'
        return ($LASTEXITCODE -eq 0)
    }
    catch { return $false }
}

# 按显式参数、项目三方库、系统命令的顺序选择解释器。
function Find-NowTimePython {
    if ($Python) {
        if (Test-NowTimePython $Python) { return (Resolve-Path -LiteralPath $Python).Path }
        throw 'The supplied -Python path must point to a 64-bit Python 3.11 python.exe.'
    }
    $library = Join-Path $paths.LibraryRoot 'Python'
    $candidates = @(Join-Path $library 'cpython-3.11-windows-x86_64-none\python.exe')
    if (Test-Path -LiteralPath $library) {
        $candidates += @(Get-ChildItem -LiteralPath $library -Filter 'cpython-3.11.*-windows-x86_64-none' -Directory |
            Sort-Object -Property LastWriteTime -Descending | ForEach-Object { Join-Path $_.FullName 'python.exe' })
    }
    $candidates += @(Get-Command python.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\WindowsApps\*' } | Select-Object -ExpandProperty Source)
    foreach ($candidate in $candidates) {
        if (Test-NowTimePython $candidate) { return $candidate }
    }
    throw 'Python 3.11 x64 was not found. Supply -Python <path-to-python.exe>.'
}

$build = $paths.Build
$venv = Initialize-NowTimeVenv $paths 'venv'
Write-Host "Model root: $($paths.ModelRoot)"
Write-Host "Library root: $($paths.LibraryRoot)"
Write-Host "Environment: $venv"
$runtime = Join-Path $venv 'Scripts\python.exe'
$runtimeW = Join-Path $venv 'Scripts\pythonw.exe'
$temp = Join-Path $build 'tmp'
New-Item -ItemType Directory -Force -Path $temp | Out-Null
$previous = @{}
foreach ($name in 'TEMP','TMP','PIP_CACHE_DIR','PYTHONUTF8','PYTHONHOME','PYTHONPATH') {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
Push-Location -LiteralPath $PSScriptRoot
try {
    $env:TEMP = $env:TMP = $temp
    $env:PIP_CACHE_DIR = Join-Path $paths.Cache 'pip-cache'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONHOME = $env:PYTHONPATH = $null
    if (-not (Test-NowTimePython $runtime) -or -not (Test-Path -LiteralPath $runtimeW -PathType Leaf)) {
        $base = Find-NowTimePython
        Write-Host "Preparing virtual environment with $base"
        & $base -I -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the project virtual environment.' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $venv 'pyvenv.cfg'))) { throw 'Invalid virtual environment.' }
    & $runtime -I -m pip install --disable-pip-version-check --no-input -r requirements.txt -r requirements-voice.txt -r requirements-desktop.txt
    if ($LASTEXITCODE -ne 0) { throw 'Could not install Python dependencies.' }
    & $runtime -I -m pip check --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency verification failed.' }
    & $runtime -I -c 'import PySide6.QtOpenGLWidgets, live2d, OpenGL.GL, numpy, httpx, win32api, PIL, comtypes, sherpa_onnx, sounddevice, pywebrtc_audio, websockets'
    if ($LASTEXITCODE -ne 0) { throw 'A native runtime component could not be loaded.' }
    & (Join-Path $PSScriptRoot 'tools\install_voice.ps1')
    & (Join-Path $PSScriptRoot 'tools\install_duplexturn.ps1')
    & $runtime -B -X utf8 -c 'from nowtime.adapters.audio.voice import _load_model; from nowtime.adapters.audio.duplex import SpeechActivity; from nowtime.adapters.audio.turn_audio import load_detector; _load_model(); SpeechActivity(); load_detector()'
    if ($LASTEXITCODE -ne 0) { throw 'The offline speech recognizer could not load its model.' }
    & (Join-Path $PSScriptRoot 'tools\workspace\Workspace.ps1') -Mode Build
    if ($LASTEXITCODE -ne 0) { throw 'The workspace viewer build failed.' }
    try {
        & (Join-Path $PSScriptRoot 'tools\capture\Capture.ps1')
    } catch {
        Write-Warning "Optional isolated window capture unavailable. $($_.Exception.Message)"
    }
    & (Join-Path $PSScriptRoot 'tools\build_launcher.ps1')
    Write-Host 'Ready. Double-click NowTime.exe.'
}
finally {
    Pop-Location
    foreach ($name in $previous.Keys) { [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process') }
}
