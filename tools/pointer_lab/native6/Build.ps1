# Development only. Build an opt-in offscreen Qt 6.12.1 experiment. No application deployment.
[CmdletBinding()]
param([string]$QtRoot = $env:NOWTIME_QT6_ROOT)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Provide the exact Qt 6.12.1 MSVC 2022 x64 QtBase SDK with -QtRoot.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$target = (New-Item -ItemType Directory -Path "$build\pointer-lab-qt6" -Force).FullName
$src = Join-Path $PSScriptRoot 'bridge.cpp'
$headers = Join-Path $PSScriptRoot '..\qt_scope.h'
$include = "$QtRoot\include"
$binary = Join-Path $target 'scene_scope.dll'
$stamp = Join-Path $target 'validated.txt'
$state = @($src, $headers, $PSCommandPath, "$include\QtWidgets\6.12.1\QtWidgets\private\qgraphicsscene_p.h")
foreach ($file in @($target,$binary,$stamp)) {
    if ((Test-Path -LiteralPath $file) -and ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected linked build path.'
    }
}
$opts = @("/I$include", "/I$QtRoot\mkspecs\win32-msvc")
$libs = @()
foreach ($mod in 'Core','Gui','Widgets') {
    $dir = "$include\Qt$mod"
    $opts += @("/I$dir","/I$dir\6.12.1","/I$dir\6.12.1\Qt$mod")
    $libs += "$QtRoot\lib\Qt6$mod.lib"
}
$state += $libs
# The private class layout depends on transitive and generated headers, not just the version.
$files = foreach ($dir in 'QtCore','QtGui','QtWidgets') {
    [IO.Directory]::GetFiles("$include\$dir", '*', [IO.SearchOption]::AllDirectories)
}
$files += [IO.Directory]::GetFiles("$QtRoot\mkspecs\win32-msvc")
[Array]::Sort($files, [StringComparer]::Ordinal)
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $rows = foreach ($path in $files) {
        $path.Substring($QtRoot.Length) + '=' + [Convert]::ToBase64String($sha.ComputeHash([IO.File]::ReadAllBytes($path)))
    }
    $tree = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($rows -join "`n"))).Replace('-', '').ToLowerInvariant()
} finally {
    $sha.Dispose()
}
if ($tree -cne '33496057fa3ebb85dd548bd62b112285a21055320aa8ca79fe634042c1b70daf') {
    throw 'Unexpected SDK contents. Use the verified QtBase headers and MSVC configuration.'
}
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$saved = @{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','CL','_CL_','LINK','_LINK_') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
Push-Location -LiteralPath $target
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $previous = if (Test-Path -LiteralPath $stamp) { [IO.File]::ReadAllText($stamp) }
    [IO.File]::WriteAllText($stamp,'',[Text.Encoding]::ASCII)
    $inputs = ((Get-FileHash -Algorithm SHA256 -LiteralPath $state).Hash -join ' ').ToLowerInvariant()
    if (-not (Test-Path -LiteralPath $binary) -or
            $previous -cne ((Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash.ToLowerInvariant() + ' ' + $inputs)) {
        $settings = & $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
        if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
        foreach ($line in $settings) {
            if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
                [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
            }
        }
        & cl.exe /nologo /LD /std:c++20 /Zc:__cplusplus /permissive- /utf-8 /MD /EHsc /O2 /W3 /guard:cf /DQT_NO_DEBUG /DQT_WIDGETS_LIB /DQT_GUI_LIB /DQT_CORE_LIB @opts "/Fe$binary" $src /link /INCREMENTAL:NO /GUARD:CF @libs
        if ($LASTEXITCODE) { throw 'Cannot build the offscreen Qt adapter.' }
    }
    $digest = (Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText($stamp,"$digest $inputs",[Text.Encoding]::ASCII)
    Write-Output 'Compiled local Qt input lab. Validate with native_probe before use.'
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
