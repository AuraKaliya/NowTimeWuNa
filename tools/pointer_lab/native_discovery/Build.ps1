# Standalone native Qt 6.12.1 experiment. No installation into any existing application.
[CmdletBinding()]
param(
    [string]$QtRoot = $env:NOWTIME_QT6_ROOT,
    [ValidateSet('1','1.25','1.5','2')][string]$Scale = '1'
)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Pass -QtRoot with the verified Qt 6.12.1 MSVC 2022 x64 SDK.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$runtime = (Resolve-Path -LiteralPath "$build\venv\Lib\site-packages\PySide6").Path
$target = (New-Item -ItemType Directory -Path "$build\pointer-lab-discovery" -Force).FullName
$tmp = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
foreach ($folder in @($build, $target, $tmp, $runtime)) {
    if ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unexpected linked folder.'
    }
}
$include = "$QtRoot\include"
$verified = @{
    "$runtime\Qt6Core.dll" = '2ddd0de52a60683fb8ae000e81755334a2892eb75e3b7a720a5cf721e6539835'
    "$runtime\Qt6Gui.dll" = 'a03a55835fc415136c6853b3606dbf2bfb54869deffefb7b9529a2c56a8ca62e'
    "$runtime\Qt6Widgets.dll" = '2cc6d2221d25d95c2571baabf6afbf7f014f2831e38939f1a206883db264ac76'
    "$runtime\plugins\platforms\qoffscreen.dll" = 'a5db827c70745f2c48f100a2077374fb0e7bdecb94d18c4abd19297810cfe070'
    "$QtRoot\lib\Qt6Core.lib" = '0acef9905ea3724d815ed43fac2a3f87413779e9430a7fef64a4e0e996d96966'
    "$QtRoot\lib\Qt6Gui.lib" = '4f47c97bf2b3abee7b1db630cccf9eed7993d0614480bb79b88f0e34e7ef229f'
    "$QtRoot\lib\Qt6Widgets.lib" = '1c5c5fb23ebcd6f3cc0dcb3aab042bcf74882f5b581f7cd1ca712c84a5ddcae1'
}
foreach ($file in $verified.Keys) {
    if ((Get-FileHash -LiteralPath $file).Hash -ne $verified[$file]) { throw "Unexpected binary $file" }
}
# Only top-level public headers and the standard MSVC platform definitions enter the build.
$files = foreach ($dir in 'include\QtCore','include\QtGui','include\QtWidgets','mkspecs\win32-msvc') {
    [IO.Directory]::GetFiles("$QtRoot\$dir")
}
[Array]::Sort($files, [StringComparer]::Ordinal)
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $rows = foreach ($path in $files) {
        $path.Substring($QtRoot.Length) + '=' + [Convert]::ToBase64String($sha.ComputeHash([IO.File]::ReadAllBytes($path)))
    }
    $tree = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($rows -join [char]10))).Replace('-', '')
} finally { $sha.Dispose() }
if ($tree -ne '07c0d0ef927f985be5696e10ca598e9e05ac86f0138a4c46e636942d4df016eb') {
    throw 'Unexpected Qt public headers or platform definitions.'
}
$opts = @("/I$include", "/I$QtRoot\mkspecs\win32-msvc")
$libs = @()
foreach ($mod in 'Core','Gui','Widgets') {
    $opts += "/I$include\Qt$mod"
    $libs += "$QtRoot\lib\Qt6$mod.lib"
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
    $env:TEMP = $env:TMP = $tmp
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $settings = & $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
    if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
    foreach ($line in $settings) {
        if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
    }
    $binary = Join-Path $target 'discovery_host.exe'
    foreach ($unit in 'observer','host') {
        $source = Join-Path $PSScriptRoot "$unit.cpp"
        $inputs = @($PSCommandPath, $source, (Join-Path $PSScriptRoot 'discovery.h'))
        $flags = @()
        if ($unit -eq 'host') {
            $inputs += Join-Path $PSScriptRoot 'fixture.h'
            $product = $binary
        } else {
            $product = Join-Path $target 'discovery_observer.dll'
            $flags += '/LD'
        }
        $stamp = Join-Path $target "$unit.validated"
        $digest = (Get-FileHash -LiteralPath $inputs).Hash -join ' '
        foreach ($path in @($product, $stamp, "$target\$unit.obj")) {
            if ((Test-Path -LiteralPath $path) -and ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Unexpected linked build product.'
            }
        }
        if ((Test-Path -LiteralPath $product) -and (Test-Path -LiteralPath $stamp) -and
            ([IO.File]::ReadAllText($stamp) -ceq "$digest $((Get-FileHash -LiteralPath $product).Hash)")) {
            continue
        }
        $log = & cl.exe /nologo @flags /std:c++20 /Zc:__cplusplus /permissive- /utf-8 /MD /EHsc /O2 /W3 /guard:cf /DNOMINMAX /DQT_NO_DEBUG /DQT_WIDGETS_LIB /DQT_GUI_LIB /DQT_CORE_LIB @opts "/Fe$product" $source /link /INCREMENTAL:NO /GUARD:CF @libs
        if ($LASTEXITCODE) { throw ("Cannot build $unit " + ($log -join [Environment]::NewLine)) }
        [IO.File]::WriteAllText($stamp,"$digest $((Get-FileHash -LiteralPath $product).Hash)",[Text.Encoding]::ASCII)
    }
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = $binary
$start.WorkingDirectory = $target
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.WindowStyle = 'Hidden'
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.StandardOutputEncoding = [Text.Encoding]::UTF8
$start.StandardErrorEncoding = [Text.Encoding]::UTF8
$envs = $start.EnvironmentVariables
$envs.Clear()
$envs['SystemRoot'] = $env:SystemRoot
$envs['WINDIR'] = $env:WINDIR
$envs['PATH'] = "$runtime;$env:SystemRoot\System32;$env:SystemRoot"
$envs['TEMP'] = $envs['TMP'] = $tmp
$envs['QT_QPA_PLATFORM'] = 'offscreen'
$envs['QT_QUICK_BACKEND'] = $envs['QSG_RHI_BACKEND'] = 'software'
$envs['QML_DISABLE_DISK_CACHE'] = '1'
$envs['QT_PLUGIN_PATH'] = "$runtime\plugins"
$envs['QT_QPA_PLATFORM_PLUGIN_PATH'] = "$runtime\plugins\platforms"
$envs['QT_STYLE_OVERRIDE'] = 'Fusion'
$envs['NOWTIME_NATIVE_FIXTURE'] = '23'
$envs['QT_SCALE_FACTOR'] = $Scale
$runs = [ordered]@{}
$baseline = $null
foreach ($phase in 'plain','startup','late') {
    $envs['NOWTIME_NATIVE_PHASE'] = $phase
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(15000)) {
            $process.Kill()
            $process.WaitForExit()
            throw 'Native offscreen test timed out.'
        }
        if ($process.ExitCode -ne 0 -or $stderr.Result) { throw ("Native test failed " + $process.ExitCode + ' ' + $stderr.Result) }
        $record = ConvertFrom-Json -InputObject $stdout.Result
        if ($record.phase -cne $phase -or $record.platform -cne 'offscreen' -or
            $record.qt -cne '6.12.1' -or -not $record.nativeOnly -or $record.sourceSignals -ne 0 -or
            $record.scale -ne [double]::Parse($Scale,[Globalization.CultureInfo]::InvariantCulture)) {
            throw 'Native environment or observation altered.'
        }
        $states = ConvertTo-Json -InputObject $record.checkpoints -Compress -Depth 10
        if ($null -eq $baseline) { $baseline = $states }
        if ($states -cne $baseline) { throw 'Editor state differs from the uninstrumented run.' }
        $runs[$phase] = $record
    } finally { $process.Dispose() }
}
if ($runs.startup.initial.links.Count -ne 8 -or $runs.late.initial.links.Count -ne 7 -or
    $runs.startup.initial.liveWitnesses -ne 2 -or $runs.late.initial.liveWitnesses -ne 0 -or
    $runs.late.afterDelegate.knownMappers -ne 2) {
    throw 'Unexplained difference in mapper visibility.'
}
$output = [ordered]@{
    platform = 'offscreen'
    qt = '6.12.1'
    scale = $runs.plain.scale
    host = (Get-FileHash -LiteralPath $binary).Hash.ToLowerInvariant()
    module = (Get-FileHash -LiteralPath "$target\discovery_observer.dll").Hash.ToLowerInvariant()
    runs = $runs
}
ConvertTo-Json -InputObject $output -Compress -Depth 24
