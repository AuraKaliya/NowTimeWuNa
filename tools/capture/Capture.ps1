# 只做增量编译与合成数据检查。没有窗口、用户输入或画面采集。
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$build = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\build')).Path
$output = Join-Path $build 'NowTimeCapture.exe'
$source = Join-Path $PSScriptRoot 'Capture.cpp'
$obj = Join-Path $build 'NowTimeCapture.obj'
$stamp = Join-Path $build 'NowTimeCapture.sha256'
function Assert-NowTimeCapturePath([string[]]$Files) {
    foreach ($item in $Files) {
        $entry = Get-Item -LiteralPath $item -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Capture build does not support reparse points.'
        }
    }
}

function Get-NowTimeCaptureDigest([string[]]$Files) {
    $values = foreach ($file in $Files) {
        (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()
    }
    return $values -join ' '
}

# 先撤销旧结果。只有当前源码、构建脚本、可执行文件三者均未变化且自测成功时才能使用。
Assert-NowTimeCapturePath @($build, $stamp)
$previous = if (Test-Path -LiteralPath $stamp -PathType Leaf) { [IO.File]::ReadAllText($stamp) }
[IO.File]::WriteAllText($stamp, '', [Text.Encoding]::ASCII)
Assert-NowTimeCapturePath @($output, $obj, $source, $PSCommandPath)
$inputs = Get-NowTimeCaptureDigest @($source, $PSCommandPath)
if (-not (Test-Path -LiteralPath $output -PathType Leaf) -or
        $previous -cne ((Get-NowTimeCaptureDigest @($output)) + ' ' + $inputs)) {
    $finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }
    $vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
    $saved = @{}
    foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH') {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    try {
        $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
        $settings = & $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
        if ($LASTEXITCODE -ne 0) { throw 'Cannot initialize MSVC.' }
        foreach ($line in $settings) {
            if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
                [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
            }
        }
        & cl.exe /nologo /std:c++20 /utf-8 /EHsc /permissive- /O2 /MT /W4 /WX /guard:cf "/Fo$obj" "/Fe$output" $source /link /INCREMENTAL:NO /GUARD:CF WindowsApp.lib D3D11.lib Dwmapi.lib User32.lib Gdi32.lib Wtsapi32.lib Advapi32.lib Ole32.lib
        if ($LASTEXITCODE -ne 0) { throw 'Cannot compile the capture helper.' }
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    }
}
$proof = (Get-NowTimeCaptureDigest @($output)) + ' ' + $inputs
& $output --self-test
if ($LASTEXITCODE -ne 0) { throw 'Capture self-test failed.' }
if ($proof -cne (Get-NowTimeCaptureDigest @($output, $source, $PSCommandPath))) {
    throw 'Capture files changed during build.'
}
[IO.File]::WriteAllText($stamp, $proof, [Text.Encoding]::ASCII)
Write-Output 'Workspace window capture self-test passed.'
