[CmdletBinding()]
param([string]$CudaLibrary)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'paths.ps1')
$paths = Get-NowTimePaths
$project = Split-Path -Parent $PSScriptRoot
$build = $paths.Build
$base = Join-Path $build 'venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $base)) { throw 'Run Setup.ps1 first.' }
$venv = Initialize-NowTimeVenv $paths 'ocr-venv'
$python = Join-Path $venv 'Scripts\python.exe'
$target = Join-Path $paths.ModelRoot 'NowTimeOCR\PP-OCRv6-small-3.10.1'
$hashes = @{
    'PP-OCRv6_det_small.onnx' = '090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f'
    'PP-OCRv6_rec_small.onnx' = '6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884'
}
$previous = @{}
foreach ($name in 'TMP','TEMP','PIP_CACHE_DIR','NOWTIME_OCR_TEST') {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
Push-Location -LiteralPath $project
try {
    $env:TEMP = $env:TMP = Join-Path $build 'tmp'
    $env:PIP_CACHE_DIR = Join-Path $paths.Cache 'pip-cache'
    New-Item -ItemType Directory -Force -Path $env:TEMP,$target | Out-Null
    if (-not (Test-Path -LiteralPath $python)) {
        & $base -I -m venv $venv
        if ($LASTEXITCODE) { throw 'Isolated environment creation failed.' }
    }
    & $python -I -m pip install --no-input --disable-pip-version-check --only-binary=:all: --index-url https://pypi.org/simple 'onnxruntime-gpu==1.32.0' 'numpy==2.4.6' 'opencv-python-headless==4.13.0.92'
    if ($LASTEXITCODE) { throw 'GPU package installation failed.' }
    if ($CudaLibrary) {
        $cuda = $cudnn = (Resolve-Path -LiteralPath $CudaLibrary).Path
    } else {
        & $python -I -m pip install --no-input --disable-pip-version-check --only-binary=:all: --require-hashes -r requirements-ocr-cuda.txt
        if ($LASTEXITCODE) { throw 'CUDA runtime installation failed.' }
        $nvidia = Join-Path $venv 'Lib\site-packages\nvidia'
        $cuda = Join-Path $nvidia 'cu13\bin\x86_64'
        $cudnn = Join-Path $nvidia 'cudnn\bin'
    }
    foreach ($dll in 'cudart64_13.dll','cublas64_13.dll','cublasLt64_13.dll','cufft64_12.dll','nvrtc64_130_0.dll') {
        if (-not (Test-Path -LiteralPath (Join-Path $cuda $dll) -PathType Leaf)) { throw "Missing $dll in $cuda." }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $cudnn 'cudnn64_9.dll') -PathType Leaf)) { throw "Missing cuDNN 9 in $cudnn." }
    & $python -I -m pip check --disable-pip-version-check
    if ($LASTEXITCODE) { throw 'GPU package verification failed.' }
    # The pinned wheel supplies ONNX weights only. No RapidOCR code is imported.
    $wheelName = 'rapidocr-3.10.1-py3-none-any.whl'
    $wheel = Join-Path $paths.Cache "wheels\$wheelName"
    if (-not (Test-Path -LiteralPath $wheel)) { $wheel = Join-Path $paths.Cache $wheelName }
    $expected = '2ee479ab844a802aaffb22b8dd3ae05b5a5f73094578cfdd533c16bf8431a31d'
    if (-not (Test-Path -LiteralPath $wheel)) {
        & $python -I -m pip download --no-deps --disable-pip-version-check --only-binary=:all: --index-url https://pypi.org/simple --dest $paths.Cache 'rapidocr==3.10.1'
        if ($LASTEXITCODE) { throw 'Model package download failed.' }
    }
    if ((Get-FileHash -LiteralPath $wheel).Hash -ne $expected) { throw 'Unexpected RapidOCR wheel.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($wheel)
    try {
        foreach ($file in $hashes.Keys) {
            $path = Join-Path $target $file
            if (-not (Test-Path -LiteralPath $path)) {
                $entry = $archive.GetEntry("rapidocr/models/$file")
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $path)
            }
            if ((Get-FileHash -LiteralPath $path).Hash -ne $hashes[$file]) {
                throw "Different model at $path. Installation stopped."
            }
        }
    } finally { $archive.Dispose() }
    # Both checks read this file. Keep the candidate only after both pass.
    $config = Join-Path $build 'ocr-cuda-dir.txt'
    $previousConfig = $null
    if ([IO.File]::Exists($config)) { $previousConfig = [IO.File]::ReadAllBytes($config) }
    $verified = $false
    try {
        [IO.File]::WriteAllLines($config, [string[]]@($cuda, $cudnn))
        & $python -I -B -X utf8 (Join-Path $PSScriptRoot 'verify_ocr.py')
        if ($LASTEXITCODE) { throw 'GPU kernel placement check failed.' }
        $env:NOWTIME_OCR_TEST = '1'
        & $base -B -X utf8 -m unittest discover -s tests -p 'test_gpu_ocr_device.py' -v
        if ($LASTEXITCODE) { throw 'GPU synthetic test failed.' }
        $verified = $true
    } finally {
        if (-not $verified) {
            if ($null -eq $previousConfig) { [IO.File]::Delete($config) }
            else { [IO.File]::WriteAllBytes($config, $previousConfig) }
        }
    }
    Write-Host 'Local OCR verified.'
} finally {
    Pop-Location
    foreach ($name in $previous.Keys) { Set-Item -LiteralPath "Env:$name" -Value $previous[$name] }
}
