# Development-only library host. Never starts the desktop Designer executable.
[CmdletBinding()]
param([string]$QtRoot = $env:NOWTIME_QT5_ROOT)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Specify -QtRoot for the Qt 5.15.2 MSVC x64 SDK.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$target = (New-Item -ItemType Directory -Path "$build\pointer-lab-designer" -Force).FullName
$output = "$target\forms.exe"
$qmake = "$QtRoot\bin\qmake.exe"
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$saved = @{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','QT_QPA_PLATFORM','QT_OPENGL','QT_PLUGIN_PATH',
                 'QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORMTHEME','QT_STYLE_OVERRIDE','QT_QPA_GENERIC_PLUGINS',
                 'QMAKEFEATURES','QMAKESPEC','QT_LOGGING_RULES','HOME','USERPROFILE','APPDATA','LOCALAPPDATA',
                 'QDESIGNERPATH','QT_DESIGNER_PLUGINS','CL','_CL_','LINK','_LINK_') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
foreach ($entry in $build,$target,$output,"$target\forms.obj","$target\Makefile","$target\profile") {
    if ((Test-Path -LiteralPath $entry) -and ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected build path.'
    }
}
if (Get-ChildItem -LiteralPath $target -Filter '*.dll') { throw 'Local runtime override.' }
Push-Location -LiteralPath $target
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:QT_OPENGL = 'software'
    $env:QT_PLUGIN_PATH = "$QtRoot\plugins"
    $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$QtRoot\plugins\platforms"
    $env:QT_QPA_GENERIC_PLUGINS = $env:QT_QPA_PLATFORMTHEME = $env:QMAKEFEATURES = $env:QMAKESPEC = $null
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:QT_STYLE_OVERRIDE = 'Fusion'
    $env:QT_LOGGING_RULES = 'qt.qpa.*=false'
    $init = & $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
    if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
    foreach ($line in $init) {
        if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
    }
    $env:Path = "$QtRoot\bin;$env:Path"
    if ((& $qmake -query QT_VERSION) -ne '5.15.2' -or
        [IO.Path]::GetFullPath((& $qmake -query QT_INSTALL_BINS)) -ne "$QtRoot\bin") { throw 'Unexpected Qt SDK.' }
    $log = & $qmake "$PSScriptRoot\forms.pro" 2>&1
    if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
    $log = & nmake.exe /NOLOGO forms.exe 2>&1
    if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
    $env:QDESIGNERPATH = $env:QT_DESIGNER_PLUGINS = $null
    $env:HOME = $env:USERPROFILE = $env:APPDATA = $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path "$target\profile" -Force).FullName
    & $output
    if ($LASTEXITCODE) { throw "Designer host probe failed ($LASTEXITCODE)." }
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
