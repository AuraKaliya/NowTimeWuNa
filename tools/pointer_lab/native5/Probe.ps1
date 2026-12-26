# Build only the independent Qt 5 control. No external window or input.
[CmdletBinding()]
param([string]$QtRoot = $env:NOWTIME_QT5_ROOT)

$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Specify the Qt 5.15.2 MSVC x64 SDK with -QtRoot.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
foreach ($name in 'bin\qmake.exe','bin\Qt5Core.dll','bin\Qt5Gui.dll','bin\Qt5Widgets.dll','plugins\platforms\qoffscreen.dll',
                    'include\QtWidgets\5.15.2\QtWidgets\private\qgraphicsscene_p.h') {
    if (-not (Test-Path -LiteralPath (Join-Path $QtRoot $name) -PathType Leaf)) { throw "Missing $name" }
}
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$target = (New-Item -ItemType Directory -Path "$build\pointer-lab-qt5" -Force).FullName
$identity = "$target\qt5_identity.h"
$output = "$target\canvas.exe"
$stamp = "$target\canvas.sha256"
foreach ($entry in $build,$target,$identity,$output,$stamp,"$target\canvas.obj","$target\Makefile") {
    if ((Test-Path -LiteralPath $entry) -and
        ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected build path.'
    }
}
foreach ($part in 'Core','Gui','Widgets') {
    if (Test-Path -LiteralPath "$target\Qt5$part.dll") { throw 'Local Qt runtime override.' }
}

# Index all three SDK include trees, generated flags, compiler and local sources.
function Get-CanvasBuildSignature {
    $files = @($PSCommandPath, "$PSScriptRoot\canvas.pro", "$PSScriptRoot\canvas.cpp",
               "$PSScriptRoot\selection.h", "$PSScriptRoot\..\qt_scope.h", "$target\Makefile", $identity, $qmake,
               (Get-Command cl.exe -CommandType Application).Source)
    foreach ($part in 'Core','Gui','Widgets') {
        $files += "$QtRoot\lib\Qt5$part.lib"
        $files += "$QtRoot\bin\Qt5$part.dll"
        $files += [IO.Directory]::GetFiles("$QtRoot\include\Qt$part", '*', [IO.SearchOption]::AllDirectories)
    }
    [Array]::Sort($files, [StringComparer]::Ordinal)
    $key = [Text.StringBuilder]::new()
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        foreach ($file in $files) {
            $digest = [Convert]::ToBase64String($sha.ComputeHash([IO.File]::ReadAllBytes($file)))
            $null = $key.AppendLine($file).AppendLine($digest)
        }
        foreach ($name in 'CL','_CL_','LINK','_LINK_','INCLUDE','LIB','LIBPATH') {
            $null = $key.AppendLine($name).AppendLine([Environment]::GetEnvironmentVariable($name))
        }
        return [Convert]::ToBase64String($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($key.ToString())))
    } finally {
        $sha.Dispose()
    }
}
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$saved = @{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','QT_QPA_PLATFORM','QT_OPENGL',
                 'QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORMTHEME','QT_STYLE_OVERRIDE',
                 'QT_QPA_GENERIC_PLUGINS','QMAKEFEATURES','QMAKESPEC','QT_LOGGING_RULES') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
Push-Location -LiteralPath $target
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:QT_OPENGL = 'software'
    $env:QT_PLUGIN_PATH = "$QtRoot\plugins"
    $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$QtRoot\plugins\platforms"
    $env:QT_QPA_GENERIC_PLUGINS = $env:QT_QPA_PLATFORMTHEME = $env:QMAKEFEATURES = $env:QMAKESPEC = $null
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
    $qmake = "$QtRoot\bin\qmake.exe"
    if ((& $qmake -query QT_VERSION) -ne '5.15.2') { throw 'Expected Qt 5.15.2.' }
    foreach ($key in @{ QT_INSTALL_BINS = 'bin'; QT_INSTALL_HEADERS = 'include'; QT_INSTALL_LIBS = 'lib' }.GetEnumerator()) {
        $actual = & $qmake -query $key.Name
        if ($LASTEXITCODE -or [IO.Path]::GetFullPath($actual) -ne "$QtRoot\$($key.Value)") {
            throw 'Qt SDK tools, runtime, libraries and headers must have the same root.'
        }
    }
    # Compile the expected paths and hashes into the probe. Check loaded modules before private access.
    $rootHex = [BitConverter]::ToString([Text.Encoding]::UTF8.GetBytes("$QtRoot\bin")).Replace('-','')
    $lines = @('#define PROBE_QT_BIN_HEX "' + $rootHex + '"')
    foreach ($part in 'Core','Gui','Widgets') {
        $digest = (Get-FileHash -Algorithm SHA256 -LiteralPath "$QtRoot\bin\Qt5$part.dll").Hash.ToLowerInvariant()
        $lines += '#define PROBE_QT_' + $part.ToUpperInvariant() + ' "' + $digest + '"'
    }
    $header = $lines -join [Environment]::NewLine
    if (-not (Test-Path -LiteralPath $identity) -or [IO.File]::ReadAllText($identity) -cne $header) {
        [IO.File]::WriteAllText($identity, $header, [Text.Encoding]::ASCII)
    }
    $log = & $qmake "$PSScriptRoot\canvas.pro" 2>&1
    if ($LASTEXITCODE) { throw ($log -join "`n") }
    $signature = Get-CanvasBuildSignature
    if (-not (Test-Path -LiteralPath $stamp) -or -not (Test-Path -LiteralPath $output) -or
        [IO.File]::ReadAllText($stamp) -cne ($signature + (Get-FileHash -LiteralPath $output).Hash)) {
        [IO.File]::WriteAllText($stamp, '', [Text.Encoding]::ASCII)
        $log = & nmake.exe /NOLOGO /A canvas.exe 2>&1
        if ($LASTEXITCODE) { throw ($log -join "`n") }
        if ($signature -cne (Get-CanvasBuildSignature)) { throw 'Probe dependencies changed during build.' }
        [IO.File]::WriteAllText($stamp, ($signature + (Get-FileHash -LiteralPath $output).Hash), [Text.Encoding]::ASCII)
    }
    & $output
    if ($LASTEXITCODE) { throw "Qt 5 probe failed ($LASTEXITCODE)." }
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
