# Dedicated Qt 5.15.2 software offscreen hosts. No external process or desktop integration.
[CmdletBinding()]
param(
    [string]$QtRoot = $env:NOWTIME_QT5_ROOT,
    [ValidateSet('Discovery','Gesture','Portable')][string]$Mode = 'Discovery',
    [ValidateSet('1','1.25','1.5','2')][string]$Scale = '1',
    [ValidateRange(0,9999)][int]$Scene = 0,
    [string]$Spec,
    [switch]$Plain,
    [switch]$Reference,
    [ValidateSet('none','restore','rebind')][string]$Change = 'none',
    [string]$ModuleHash,
    [switch]$BuildOnly,
    [switch]$RunOnly,
    [ValidateCount(1,128)][hashtable[]]$Cases
)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Pass -QtRoot with the verified Qt 5.15.2 MSVC 2019 x64 SDK.' }
$portable = $Mode -eq 'Portable'
$gesture = $Mode -eq 'Gesture' -or $portable
if (-not $portable -and ($Reference -or $ModuleHash -or $Change -ne 'none')) {
    throw 'Reference, Change and ModuleHash are only for Portable.'
}
if ($portable) {
    $Mode = 'Portable'
    $hostName = 'portable_host'
    $handler = 'gesture'
    if ($Reference) {
        if ($Spec -or $Change -ne 'none' -or $BuildOnly) { throw 'Reference requires an isolated plain run.' }
        $Plain = $true
    }
    if ($ModuleHash -and $ModuleHash -notmatch '\A[0-9a-f]{64}\z') { throw 'Unexpected module digest.' }
} elseif ($gesture) {
    $Mode = 'Gesture'
    $hostName = 'gesture_host'
    $handler = 'gesture'
} else {
    $Mode = 'Discovery'
    $hostName = 'discovery_host'
    $handler = 'inspect'
}
$batch = $PSBoundParameters.ContainsKey('Cases')
if ($BuildOnly -and ($RunOnly -or $batch)) { throw 'BuildOnly cannot be combined with run options.' }
if ($batch) {
    if ($Spec -or $Plain -or $PSBoundParameters.ContainsKey('Scene')) {
        throw 'Specify Scene, Plain and Spec only within Cases.'
    }
} else {
    $Cases = @(@{ Scene = $Scene; Spec = [string]$Spec; Plain = $Plain.IsPresent })
}

# Normalize and validate the entire batch before starting any child.
$requests = foreach ($row in $Cases) {
    if (-not $row -or -not $row.ContainsKey('Scene') -or
        @($row.Keys | Where-Object { $_ -notin 'Scene','Spec','Scale','Plain' }).Count -or
        ($row.Scene -isnot [int] -and $row.Scene -isnot [long]) -or $row.Scene -lt 0 -or $row.Scene -gt 9999 -or
        ($row.ContainsKey('Plain') -and $row['Plain'] -isnot [bool]) -or
        ($row.ContainsKey('Spec') -and $row['Spec'] -isnot [string])) {
        throw 'Invalid case fields.'
    }
    $ratio = if ($row.ContainsKey('Scale')) { [string]$row.Scale } else { $Scale }
    if ($ratio -notin '1','1.25','1.5','2') { throw 'Unsupported case scale.' }
    $scope = [string]$row['Spec']
    if ($portable) {
        if ($row.Scene -gt 99 -or ($row['Plain'] -and $scope)) { throw 'Invalid portable input.' }
        if (-not $BuildOnly -and -not $row['Plain'] -and
            (-not $ModuleHash -or $scope -cnotmatch '\Aseries(?:(?:-(?:0|[1-9][0-9]{0,5})){7}){2,6}\z')) {
            throw 'Portable requires a verified gesture module and two to six grants.'
        }
    } elseif ($gesture) {
        if (($scope -or (-not $BuildOnly -and -not $row['Plain'])) -and $scope -cnotmatch '\Adrag(?:-(?:0|[1-9][0-9]{0,5})){7}\z') {
            throw 'Expected a bounded numeric gesture specification.'
        }
    } else {
        if ($scope -and $scope -cne 'inspect') { throw 'Discovery only accepts inspect.' }
        $scope = 'inspect'
    }
    @{ Scene = [string]$row.Scene; Spec = $scope; Scale = $ratio; Plain = [bool]$row['Plain'] }
}
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$src = (Resolve-Path -LiteralPath "$PSScriptRoot\..\native_discovery").Path
$target = "$build\pointer-lab-plugin5\$Mode"
$tmp = "$build\tmp"
$runtime = "$QtRoot\bin"
$include = "$QtRoot\include"
$binary = "$target\$($hostName)5.exe"
$moduleRoot = if ($portable) { "$build\pointer-lab-plugin5\Gesture" } else { $target }
$module = "$moduleRoot\generic\nowtime_lab.dll"
$checkModule = -not $portable -or [bool]$ModuleHash
foreach ($folder in @($build, "$build\pointer-lab-plugin5", $target, "$target\generic", $tmp)) {
    $null = New-Item -ItemType Directory -Path $folder -Force
    if ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unexpected linked build directory.'
    }
}
$verified = @{
    "$runtime\moc.exe" = 'ce5c0577016a076910f8817270a10b645aef9aeee6e28d4a6f063f7f0e3fb478'
    "$runtime\Qt5Core.dll" = '8d2ff4ce9096ddccc4f4cd62c2e41fc854cfd1b0d6e8d296645a7f5fd4ae565a'
    "$runtime\Qt5Gui.dll" = '5e7d2d41b8b92a880e83b8cc0ca173f5da61218604186196787ee1600956be1e'
    "$runtime\Qt5Widgets.dll" = '3788c669d4b645e5a576de9fc77fca776bf516d43c89143dc2ca28291ba14358'
    "$QtRoot\plugins\platforms\qoffscreen.dll" = '54097626faae718a4bc8e436c85b4ded8f8fb7051b2b9563a29aee4ed5c32b7b'
    "$QtRoot\lib\Qt5Core.lib" = '745b11319d24cac1d2427ffb52bdba6aed7ad51fc1b62e7d8f7aaecbd54b360c'
    "$QtRoot\lib\Qt5Gui.lib" = '4fc8173fd66d19b49fafee73ee5e93ccd37f5835adfe2ddd4a7494814a01cf82'
    "$QtRoot\lib\Qt5Widgets.lib" = '6a88bcea7d30d4c3aa68a933355eb1d15a318e07ca2880049d3c55e60a850bf2'
}
if ($gesture) {
    $verified["$runtime\Qt5Test.dll"] = 'a0b9002635c696a5a24ee5b83669a28f7955c7937c1b4ffe925e3c3829c9deff'
    $verified["$QtRoot\lib\Qt5Test.lib"] = '9c4833121df8d87725371134bcc7408683c9a2bafcdfe6b98921aff663727ee3'
}
foreach ($file in $verified.Keys) {
    if ((Get-FileHash -LiteralPath $file).Hash -ne $verified[$file]) { throw "Unexpected binary $file" }
}

# Validate top-level public SDK headers separately from optional QtTest.
function Test-PublicHeaders([string[]]$Folders, [string]$Expected) {
    $files = foreach ($dir in $Folders) { [IO.Directory]::GetFiles("$QtRoot\$dir") }
    [Array]::Sort($files, [StringComparer]::Ordinal)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $rows = foreach ($path in $files) {
            $path.Substring($QtRoot.Length) + '=' + [Convert]::ToBase64String($sha.ComputeHash([IO.File]::ReadAllBytes($path)))
        }
        $tree = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($rows -join [char]10))).Replace('-', '')
    } finally { $sha.Dispose() }
    if ($tree -ne $Expected) { throw 'Unexpected Qt public headers or platform definitions.' }
}
Test-PublicHeaders @('include\QtCore','include\QtGui','include\QtWidgets','mkspecs\win32-msvc') '384c060ad6c3fedc290651cda107016297ebc41bf194452acab17fd51cd74446'
if ($gesture) {
    Test-PublicHeaders @('include\QtTest') '8a68277841e9117be902ee35f38eecb8929fcc5fe06edfedabfa36806a2c742b'
    # 手势实验在单线程宿主内只读核对本版 Qt 的连接。拒绝混入其它版本的 SDK。
    Test-PublicHeaders @('include\QtCore\5.15.2\QtCore\private') '301B95ADDD219042F1D04F3E9006D9C5F61B9BB8FB679AA6BB7485A39DD828FC'
}

# Reuse the exact host for plain and instrumented runs. Handle DLL dependencies separately.
$privateDirs = @($target, "$target\generic")
if ($portable -and $checkModule) { $privateDirs += @($moduleRoot, "$moduleRoot\generic") }
foreach ($dir in $privateDirs) {
    if ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unexpected linked module directory.'
    }
    foreach ($entry in Get-ChildItem -LiteralPath $dir -Force) {
        if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($entry.Extension -eq '.dll' -and $entry.FullName -ne $module) -or
            ($entry.PSIsContainer -and $entry.FullName -notin "$target\generic","$moduleRoot\generic")) {
            throw "Unexpected entry in private build directory $($entry.Name)"
        }
    }
}
$artifacts = @{}
$jobs = @()
foreach ($unit in 'host', 'plugin') {
    $inputs = @($PSCommandPath)
    if ($unit -eq 'host') {
        $sources = @("$PSScriptRoot\$hostName.cpp")
        if (-not $gesture) { $inputs += "$src\fixture.h" }
        $product = $binary
    } else {
        if (-not $checkModule) { continue }
        $inputs += @("$src\discovery.h", "$PSScriptRoot\keys.json", "$PSScriptRoot\primary.h")
        if ($gesture) { $inputs += "$PSScriptRoot\impact.h" }
        $sources = @("$PSScriptRoot\plugin.cpp", "$src\observer.cpp", "$PSScriptRoot\$handler.cpp")
        $product = $module
    }
    $stamp = if ($unit -eq 'plugin') { "$moduleRoot\plugin.validated" } else { "$target\host.validated" }
    $digest = (Get-FileHash -LiteralPath ($inputs + $sources)).Hash -join ' '
    if ((Test-Path -LiteralPath $product) -and (Test-Path -LiteralPath $stamp)) {
        $artifacts[$unit] = (Get-FileHash -LiteralPath $product).Hash
        if ($portable -and $unit -eq 'plugin' -and $artifacts.plugin -ne $ModuleHash) {
            throw 'Portable requires the exact approved Gesture build.'
        }
        if ([IO.File]::ReadAllText($stamp) -ceq "$digest $($artifacts[$unit])") { continue }
    }
    if ($RunOnly -or ($portable -and $unit -eq 'plugin')) { throw "Missing or stale $unit product. Build first." }
    $jobs += @{ unit = $unit; product = $product; sources = $sources; stamp = $stamp; digest = $digest }
}
if ($jobs.Count) {
    # Qt 5.15.2 still uses stdext checked iterators available in VS 2022.
    $finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = & $finder -latest -version '[17.0,18.0)' -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'Visual Studio 2022 with x64 C++ is required.' }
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
        foreach ($job in $jobs) {
            $opts = @("/I$include", "/I$QtRoot\mkspecs\win32-msvc", "/I$src")
            $libs = @()
            foreach ($mod in 'Core','Gui','Widgets') {
                $opts += "/I$include\Qt$mod"
                $libs += "$QtRoot\lib\Qt5$mod.lib"
            }
            if ($job.unit -eq 'plugin') {
                $opts += @("/I$target", '/LD', '/DNOWTIME_NATIVE_PLUGIN')
                if ($gesture) {
                    $opts += @('/DNOWTIME_GESTURE', "/I$include\QtCore\5.15.2", "/I$include\QtCore\5.15.2\QtCore")
                }
                $log = & "$runtime\moc.exe" "-I$include" "-I$include\QtCore" "-I$include\QtGui" "-I$PSScriptRoot" "$PSScriptRoot\plugin.cpp" -o "$target\plugin.moc"
                if ($LASTEXITCODE) { throw "Cannot generate plugin metadata $log" }
            } elseif ($gesture) {
                $opts += @("/I$include\QtTest", '/DQT_TESTLIB_LIB')
                $libs += "$QtRoot\lib\Qt5Test.lib"
            }
            $flags = @('/nologo','/std:c++17','/Zc:__cplusplus','/permissive-','/utf-8','/MD','/EHsc','/O2','/W3','/guard:cf',
                '/D_SILENCE_STDEXT_ARR_ITERS_DEPRECATION_WARNING','/DNOMINMAX','/DQT_NO_DEBUG','/DQT_WIDGETS_LIB','/DQT_GUI_LIB','/DQT_CORE_LIB')
            $sources = $job.sources
            $log = & cl.exe @flags @opts "/Fe$($job.product)" @sources /link /INCREMENTAL:NO /GUARD:CF @libs
            if ($LASTEXITCODE) { throw ("Cannot build " + $job.unit + ' ' + ($log -join [Environment]::NewLine)) }
            $artifacts[$job.unit] = (Get-FileHash -LiteralPath $job.product).Hash
            [IO.File]::WriteAllText($job.stamp, "$($job.digest) $($artifacts[$job.unit])", [Text.Encoding]::ASCII)
        }
    } finally {
        Pop-Location
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    }
}
if ($BuildOnly) {
    [ordered]@{host = $artifacts.host.ToLowerInvariant()
        module = if ($checkModule) { $artifacts.plugin.ToLowerInvariant() } else { $null }} | ConvertTo-Json -Compress
    return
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
$envs['QT_PLUGIN_PATH'] = if ($checkModule) { "$moduleRoot;$QtRoot\plugins" } else { "$QtRoot\plugins" }
if ($portable) {
    $envs['NOWTIME_LAB_PASS'] = if ($Reference) { 'sample' } else { 'operate' }
    $envs['NOWTIME_LAB_CHANGE'] = $Change.ToLowerInvariant()
}
$envs['QT_QPA_PLATFORM_PLUGIN_PATH'] = "$QtRoot\plugins\platforms"
$envs['QT_STYLE_OVERRIDE'] = 'Fusion'
$envs['NOWTIME_NATIVE_FIXTURE'] = '24'
$reports = foreach ($request in $requests) {
    if ((Get-FileHash -LiteralPath $binary).Hash -cne $artifacts.host -or
        ($checkModule -and (Get-FileHash -LiteralPath $module).Hash -cne $artifacts.plugin)) {
        throw 'Products changed during run.'
    }
    $envs['NOWTIME_LAB_SCENE'] = $request.Scene
    $envs['QT_SCALE_FACTOR'] = $request.Scale
    if ($request.Plain) {
        $envs['NOWTIME_NATIVE_PHASE'] = 'plain'
        $start.Arguments = ''
    } else {
        $envs['NOWTIME_NATIVE_PHASE'] = 'generic'
        $start.Arguments = "-plugin nowtime-lab:$($request.Spec)"
    }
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
        $lines = @($stdout.Result -split '\r?\n' | Where-Object { $_ })
        if ($lines.Count -ne (2 - [int]$request.Plain)) { throw "Unexpected number of reports $($lines.Count)" }
        foreach ($line in $lines) { $null = ConvertFrom-Json -InputObject $line }
        $lines
    } finally { $process.Dispose() }
}
$reports
