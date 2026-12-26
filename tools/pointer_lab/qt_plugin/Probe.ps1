# Qt 5 public plug-in API, isolated fixture only. No machine/user environment or SDK edits.
[CmdletBinding()]
param([string]$QtRoot = $env:NOWTIME_QT5_ROOT)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Specify -QtRoot for Qt 5.15.2 MSVC x64.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$target = "$build\pointer-lab-plugin"
$qmake = "$QtRoot\bin\qmake.exe"
$exe = "$target\pointer_lab_fixture.exe"
foreach ($entry in $build,$target,"$target\host","$target\plugin","$target\generic","$build\tmp") {
    if ((Test-Path -LiteralPath $entry) -and ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected linked build path.'
    }
    $null = New-Item -ItemType Directory -Path $entry -Force
}
if ((Get-ChildItem -LiteralPath $target -Force -Recurse -Attributes ReparsePoint) -or
    (Get-ChildItem -LiteralPath $target -Filter 'Qt5*.dll' -Recurse)) { throw 'Unexpected build tree.' }
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }

# Reuse independent qmake caches for the unchanged application and plug-in.
function Build-InputExperiment([string]$part) {
    Push-Location -LiteralPath "$target\$part"
    try {
        $config = if ($part -eq 'plugin') { 'CONFIG+=experiment_plugin' } else { 'CONFIG-=experiment_plugin' }
        $log = & $qmake "$PSScriptRoot\lab.pro" $config 2>&1
        if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
        $log = & nmake.exe /NOLOGO 2>&1
        if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
    } finally { Pop-Location }
}

# The host is unaware of the expected result. Evaluate its native observations here.
function Test-InputExperiment([string]$spec) {
    $raw = if ($spec) { & $exe -plugin $spec } else { & $exe }
    if ($LASTEXITCODE) { throw "Fixture failed ($LASTEXITCODE)." }
    $data = $raw | ConvertFrom-Json
    $enabled = $spec -eq 'nowtime-lab5:trial'
    if ($data.platform -ne 'offscreen' -or $data.qt -ne '5.15.2' -or $data.cases.Count -ne 20) {
        throw 'Incomplete fixture report.'
    }
    foreach ($case in $data.cases) {
        $native = -not $enabled -or $case.mode -in 'outside','ordinary'
        $change = $enabled -and $case.mode -in 'normal','reverse','nested'
        # Native double-click ends composition and can notify once without changing the actual document.
        $notices = [int]($change -or ($native -and $case.mode -eq 'preedit'))
        if (-not ($case.ready -and $case.focus -and $case.history) -or $change -ne $case.marked -or
            $change -eq $case.untouched -or $case.notices -ne $notices -or $native -ne $case.native -or
            $native -eq $case.preserved -or $case.nested -ne ($enabled -and $case.mode -eq 'nested')) {
            throw ("Input experiment mismatch [$spec] " + ($case | ConvertTo-Json -Compress))
        }
    }
    return $data
}

$saved = @{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','QT_QPA_PLATFORM','QT_OPENGL',
                 'QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORMTHEME','QT_STYLE_OVERRIDE',
                 'QT_QPA_GENERIC_PLUGINS','QMAKEFEATURES','QMAKESPEC','QT_LOGGING_RULES','CL','_CL_','LINK','_LINK_') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
Push-Location -LiteralPath $target
try {
    $env:TEMP = $env:TMP = "$build\tmp"
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:QT_OPENGL = 'software'
    $env:QT_PLUGIN_PATH = "$QtRoot\plugins"
    $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$QtRoot\plugins\platforms"
    $env:QT_QPA_GENERIC_PLUGINS = $env:QT_QPA_PLATFORMTHEME = $env:QMAKEFEATURES = $env:QMAKESPEC = $null
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:QT_STYLE_OVERRIDE = 'Fusion'
    $env:QT_LOGGING_RULES = 'qt.qpa.*=false'
    $init = & $env:ComSpec /d /c ('call "' + $vs + '\VC\Auxiliary\Build\vcvars64.bat" >nul && set')
    if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
    foreach ($line in $init) {
        if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
    }
    $env:Path = "$QtRoot\bin;$env:Path"
    if ((& $qmake -query QT_VERSION) -ne '5.15.2') { throw 'Expected Qt 5.15.2.' }
    if ([IO.Path]::GetFullPath((& $qmake -query QT_INSTALL_BINS)) -ne "$QtRoot\bin") { throw 'Qt SDK mismatch.' }
    Build-InputExperiment 'host'
    $sha = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
    $hex = [BitConverter]::ToString([Text.Encoding]::UTF8.GetBytes($exe.Replace('\','/'))).Replace('-','')
    $binding = '#define FIXTURE_PATH "' + $hex + '"' + [Environment]::NewLine + '#define FIXTURE_SHA "' + $sha + '"'
    $header = "$target\plugin\fixture.h"
    if (-not (Test-Path -LiteralPath $header) -or [IO.File]::ReadAllText($header) -cne $binding) {
        [IO.File]::WriteAllText($header, $binding, [Text.Encoding]::ASCII)
    }
    Build-InputExperiment 'plugin'
    $plain = Test-InputExperiment ''
    $denied = Test-InputExperiment 'nowtime-lab5:other'
    $active = Test-InputExperiment 'nowtime-lab5:trial'
    if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne $sha) { throw 'Host changed during trial.' }
    [pscustomobject]@{ verified = $true; qt = $active.qt; platform = $active.platform; scale = $active.scale
        host_sha256 = $sha; controls = @{ baseline = $plain.cases; refused = $denied.cases }
        enabled = $active.cases } | ConvertTo-Json -Depth 7 -Compress
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
