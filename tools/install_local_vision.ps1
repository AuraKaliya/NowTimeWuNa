[CmdletBinding()]
param([string]$LibraryRoot, [string]$ModelRoot)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'paths.ps1')
$paths = Get-NowTimePaths
if (-not $LibraryRoot) { $LibraryRoot = $paths.LibraryRoot }
if (-not $ModelRoot) { $ModelRoot = $paths.ModelRoot }
$project = Split-Path -Parent $PSScriptRoot
$cache = if ($paths.Cache -eq $paths.Build) {
    Join-Path $paths.Build 'local-vision-cache'
} else {
    Join-Path $paths.Cache 'local-vision'
}
$bin = Join-Path $LibraryRoot 'llama.cpp\b13693-cuda13.5'
$model = Join-Path $ModelRoot 'Qwen3-VL\2B-Instruct-GGUF-52d6c8ff'
$release = 'https://github.com/ggml-org/llama.cpp/releases/download/b13693'
$weights = 'https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503'

# 仅复用校验通过的压缩包，下载中的文件不作为正式安装结果。
function Get-VerifiedVisionFile([string]$Base, [string]$Name, [string]$Sha) {
    $part = Join-Path $cache "$Name.part"
    $archive = Join-Path $cache $Name
    if ((Test-Path -LiteralPath $archive) -and (Get-FileHash -LiteralPath $archive).Hash -eq $Sha) {
        return $archive
    }
    if (!(Test-Path -LiteralPath $part) -or (Get-FileHash -LiteralPath $part).Hash -ne $Sha) {
        Write-Host "Fetching $Name"
        curl.exe --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --retry 2 --connect-timeout 25 --max-time 1200 --output $part "$Base/$Name"
        if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $part).Hash -ne $Sha) {
            throw "Cannot verify $Name"
        }
    }
    return $part
}

# 只解压服务需要的程序、动态库和许可文件。
function Install-VisionRuntime([string]$Name, [string]$Sha) {
    $zip = [IO.Compression.ZipFile]::OpenRead((Get-VerifiedVisionFile $release $Name $Sha))
    try {
        foreach ($entry in $zip.Entries) {
            if ($entry.FullName -notmatch '^(llama-server\.exe|LICENSE-[a-z0-9_-]+|(?:ggml-(?:base|cuda|cpu-[a-z0-9_-]+)|ggml|mtmd|libomp|llama(?:-common|-server-impl)?|cublas(?:Lt)?64_13|cudart64_13)\.dll)$') { continue }
            $dest = Join-Path $bin $entry.Name
            $stream = $entry.Open()
            try { $digest = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash }
            finally { $stream.Dispose() }
            if (!(Test-Path -LiteralPath $dest)) {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest)
            }
            if ((Get-FileHash -LiteralPath $dest).Hash -ne $digest) {
                throw "Different file installed at $dest. Refusing to overwrite."
            }
        }
    } finally { $zip.Dispose() }
}

# 校验已安装的文件或安装缺少的模型权重。
function Install-VisionWeight([string]$Name, [string]$Sha) {
    $path = Join-Path $model $Name
    if (!(Test-Path -LiteralPath $path)) {
        $download = Get-VerifiedVisionFile $weights $Name $Sha
        Move-Item -LiteralPath $download -Destination $path
    }
    if ((Get-FileHash -LiteralPath $path).Hash -ne $Sha) {
        throw "Different file installed at $path. Refusing to overwrite."
    }
}

$previousTemp = $env:TEMP
$previousTmp = $env:TMP
try {
    $env:TEMP = $env:TMP = Join-Path $project 'build\tmp'
    New-Item -ItemType Directory -Force -Path $cache,$bin,$model,$env:TMP | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Install-VisionRuntime 'llama-b13693-bin-win-cuda-13.5-x64.zip' '4ac740fecb2ade8d351e59750602025a2f050e16e283a3d70732ff34e492fe9c'
    Install-VisionRuntime 'cudart-llama-bin-win-cuda-13.5-x64.zip' 'c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba'
    Install-VisionWeight 'Qwen3VL-2B-Instruct-Q4_K_M.gguf' '089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae'
    Install-VisionWeight 'mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf' 'f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82'
    Write-Host "Verified $bin and $model"
} finally {
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
}
