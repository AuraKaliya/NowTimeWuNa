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

# Cross-check the full matrix for both classes. The host provides observations, not expected modes.
function Test-ModelObservations($data, [bool]$enabled) {
    $changes = 'normal','sort','draft','unrelated','nested','history'
    $modes = $changes + @('target_draft','selected','takeover','aba','locked','readonly','redo','macro',
        'veto','outside','ordinary','broad','hidden_draft','late_draft','late_takeover','late_hide','late_name',
        'replace','motion','escape','number','withdraw','late_stop','detached_redo','limit','ambiguous')
    if ($data.models.Count -ne 64 -or $data.drags.Count -ne 6 -or $data.lifetimes.Count -ne 10 -or
        $data.refreshes.Count -ne 8 -or $data.reversals.Count -ne 12) { throw 'Incomplete model observations.' }
    foreach ($editor in 'QTableView','QTreeView') {
        $cells = @($data.models | Where-Object editor -eq $editor)
        $drags = @($data.drags | Where-Object editor -eq $editor)
        $life = @($data.lifetimes | Where-Object editor -eq $editor)
        $refresh = @($data.refreshes | Where-Object editor -eq $editor)
        $reentry = @($data.reversals | Where-Object editor -eq $editor)
        $variants = $refresh | ForEach-Object { [int]$_.sorted * 2 + [int]$_.hidden }
        $pumps = $reentry | ForEach-Object { $_.pump + [int]$_.undo }
        if (($cells.mode | Sort-Object) -join ',' -ne (($modes | Sort-Object) -join ',') -or
            ($drags.order | Sort-Object) -join ',' -ne 'control,peer_first,user_first' -or
            ($life.mode | Sort-Object) -join ',' -ne 'held,proxy,rebind,reset,view' -or
            ($variants | Sort-Object) -join ',' -ne '0,1,2,3' -or
            ($pumps | Sort-Object) -join ',' -ne 'loop0,loop1,poll0,poll1,wait0,wait1') { throw "Incomplete variants for $editor." }

        foreach ($row in $cells) {
            $mode = $row.mode
            $native = -not $enabled -or $mode -in 'outside','ordinary'
            $change = $enabled -and $mode -in $changes
            $attempt = $enabled -and $mode -in 'history','nested','veto'
            $history = if ($change -and $mode -eq 'history') { '3,2,1,0,1,2,3' } else { '' }
            if (-not ($row.ready -and $row.staged -and $row.queued -and $row.type -and $row.released -and
                       $row.history -and $row.others) -or $row.foreign -ne 0 -or $row.marked -ne $change -or
                $row.untouched -eq $change -or $row.notices -ne [int]$change -or $row.privateEditor -ne $change -or
                $row.attempts -ne [int]$attempt -or $row.pressed -ne [int]$native -or $row.ups -ne [int]$native -or
                $row.moves -ne [int]($native -and $mode -in 'motion','withdraw') -or
                $row.native -ne ($native -and $mode -ne 'motion') -or $row.stable -eq $native -or
                (-not $native -and -not $row.draftSafe) -or ($mode -eq 'sort' -and -not $row.remapped) -or
                ($enabled -and $mode -in 'draft','target_draft' -and -not $row.userCommit) -or
                ($enabled -and $mode -eq 'draft' -and -not $row.typed) -or
                $row.stopped -ne ($enabled -and $mode -eq 'late_stop') -or
                $row.nested -ne ($enabled -and $mode -eq 'nested') -or ($row.indices -join ',') -ne $history) {
                throw ("Cell mismatch [$enabled] " + ($row | ConvertTo-Json -Compress))
            }
        }

        # Each run contains a user-only drag. Require six identical samples, including intermediate signals.
        $reference = ($drags | Where-Object order -eq 'control').trace
        if (($reference -split '\|').Count -ne 6) { throw "Incomplete drag trace for $editor." }
        foreach ($row in $drags) {
            $change = $enabled -and $row.order -ne 'control'
            $pair = $enabled -or $row.order -eq 'control'
            if (-not $row.others -or $row.marked -ne $change -or $row.changes -ne [int]$change -or
                $row.held -ne ($enabled -and $row.order -eq 'peer_first') -or
                $row.pair -ne $pair -or ($row.trace -ceq $reference) -ne $pair) {
                throw ("Drag mismatch " + ($row | ConvertTo-Json -Compress))
            }
        }
        foreach ($row in $life) {
            if (-not ($row.safe -and $row.other) -or $row.level -ne 1 -or $row.fresh -ne $enabled -or $row.row -ne [int](-not $enabled)) {
                throw ("Lifetime mismatch " + ($row | ConvertTo-Json -Compress))
            }
        }
        # A deliberately broad native refresh loses the draft in the sorted projection, even if hidden.
        foreach ($row in $refresh) {
            if (-not ($row.ready -and $row.unchanged) -or $row.lost -ne $row.sorted -or
                $row.preserved -eq $row.sorted -or $row.first -ne [int](-not $row.sorted) -or
                $row.last -ne (2 + [int]$row.sorted) -or $row.user -ne [int]$row.sorted) {
                throw ("Refresh mismatch " + ($row | ConvertTo-Json -Compress))
            }
        }
        foreach ($row in $reentry) {
            if (-not $row.history -or $row.pumps -ne 1 -or $row.attempts -ne 1 -or $row.reentered -ne 0) {
                throw ("Undo reentry mismatch " + ($row | ConvertTo-Json -Compress))
            }
        }
    }
}

# The same user drag is run alone and with peer events. Compare every sample, not just the final position.
function Test-CanvasObservations($data, [bool]$enabled) {
    $writes = 'held','after','other_view','typing','normal','replayed','serial'
    $modes = $writes + @('control','early','cross','withdraw','locked','selected','focus','caret','overlap',
        'preedit','cold','redo','open','alias','away','widget','late_alias','takeover','late_focus','late_cursor',
        'move','obstruct','escape','outside','ordinary','spacing','join','late_open','late_view','detach','rebuild',
        'unmounted','grab','no_change','override')
    if ($data.canvas.Count -ne 84) { throw 'Incomplete canvas observations or font unavailable.' }
    foreach ($rotated in $false,$true) {
        $cases = @($data.canvas | Where-Object rotated -eq $rotated)
        if ((($cases.mode | Sort-Object) -join ',') -ne (($modes | Sort-Object) -join ',')) {
            throw 'Missing canvas variant.'
        }
        $control = ($cases | Where-Object mode -eq 'control').path
        $early = ($cases | Where-Object mode -eq 'early').path
        foreach ($row in $cases) {
            $mode = $row.mode
            $drag = $mode -in 'control','early','held','after','other_view','cross','withdraw','rebuild'
            $alone = $mode -in 'control','early'
            $native = -not $enabled -or $mode -in 'ordinary','outside'
            $received = if ($alone -or -not $native -or $mode -eq 'ordinary') { 0 } else { 3 }
            $change = $enabled -and $mode -in $writes
            $partial = $enabled -and $mode -eq 'override'
            $serial = $change -and $mode -eq 'serial'
            $diverted = $native -and $mode -eq 'typing'
            $ended = $native -and $mode -eq 'preedit'
            $commands = [int]($change -or $diverted) + 2 * [int]$partial
            $delta = $commands + [int]($ended -or $mode -in 'open','join','late_open')
            $track = if ($mode -in 'early','after') { $early } else { $control }
            if (-not ($row.ready -and $row.history) -or $row.received -ne $received -or
                $row.deferred -eq ($diverted -or $ended) -or $row.layout -eq ($diverted -or $ended) -or
                $row.diverted -ne $diverted -or $row.sibling -eq $diverted -or
                $row.preserved -ne ($drag -or -not $native) -or $row.typed -ne ($change -and $mode -eq 'typing') -or
                $row.composition -ne ($enabled -and $mode -eq 'preedit') -or
                $row.shift -ne ($mode -eq 'spacing') -or $row.revision -ne $delta -or
                $row.linked -ne ($enabled -and $mode -eq 'widget') -or
                $row.partial -ne $partial -or $row.retryChanged -or $row.serial -ne $serial -or
                $row.marked -ne $change -or $row.pristine -eq ($change -or $partial -or $diverted) -or
                ($row.ink -gt 0) -ne ($change -or $partial) -or $row.commands -ne $commands -or
                $row.notices -ne ($commands + [int]$ended) -or $row.replay -ne (6 * [int]($change -and -not $serial)) -or
                $row.held -ne ($change -and $mode -in 'held','other_view') -or $row.moved -ne $drag -or
                ($drag -and (($row.path -split '\|').Count -ne 6 -or ($row.path -ceq $track) -ne ($alone -or $enabled))) -or
                ($change -and ($row.lines -gt 1) -ne $rotated)) {
                throw ("Canvas mismatch [$enabled] " + ($row | ConvertTo-Json -Compress))
            }
        }
    }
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
    Test-ModelObservations $data $enabled
    Test-CanvasObservations $data $enabled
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
    foreach ($rotated in $false,$true) {
        foreach ($mode in 'control','early') {
            $sample = ($plain.canvas | Where-Object { $_.mode -eq $mode -and $_.rotated -eq $rotated }).path
            foreach ($group in $denied,$active) {
                $actual = ($group.canvas | Where-Object { $_.mode -eq $mode -and $_.rotated -eq $rotated }).path
                if ($sample -cne $actual) { throw 'Canvas user-only trajectory changed.' }
            }
        }
    }
    foreach ($editor in 'QTableView','QTreeView') {
        $raw = ($plain.drags | Where-Object { $_.editor -eq $editor -and $_.order -eq 'control' }).trace
        foreach ($group in $denied,$active) {
            $reference = ($group.drags | Where-Object { $_.editor -eq $editor -and $_.order -eq 'control' }).trace
            if ($raw -cne $reference) { throw "Native drag control changed for $editor." }
        }
    }
    if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne $sha) { throw 'Host changed during trial.' }
    [pscustomobject]@{ verified = $true; qt = $active.qt; platform = $active.platform; scale = $active.scale
        host_sha256 = $sha; controls = @{ baseline = $plain.cases; refused = $denied.cases }
        enabled = $active.cases; models = @{ baseline = $plain.models; refused = $denied.models; enabled = $active.models }
        lifetimes = @{ baseline = $plain.lifetimes; refused = $denied.lifetimes; enabled = $active.lifetimes }
        refreshes = @{ baseline = $plain.refreshes; refused = $denied.refreshes; enabled = $active.refreshes }
        reversals = @{ baseline = $plain.reversals; refused = $denied.reversals; enabled = $active.reversals }
        canvas = @{ baseline = $plain.canvas; refused = $denied.canvas; enabled = $active.canvas }
        drags = @{ baseline = $plain.drags; refused = $denied.drags; enabled = $active.drags } } | ConvertTo-Json -Depth 7 -Compress
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
