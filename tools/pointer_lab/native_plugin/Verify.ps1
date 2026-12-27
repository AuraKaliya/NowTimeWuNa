# Discovery acceptance only. The gesture harness verifies its own independent host.
[CmdletBinding()]
param(
    [string]$QtRoot = $env:NOWTIME_QT5_ROOT,
    [ValidateCount(1,64)][ValidateSet('1','1.25','1.5','2')][string[]]$Scale = @('1','1.25','1.5','2')
)
$ErrorActionPreference = 'Stop'
$runner = Join-Path $PSScriptRoot 'Build.ps1'
$commands = @{ QtRoot = $QtRoot; Mode = 'Discovery' }
$identity = & $runner @commands -BuildOnly

# Reject a different capability or malformed scope before loading any module.
$rejections = foreach ($invalid in 'drag-23-99-440-8-4-27-1','Inspect','inspect extra') {
    try {
        $null = & $runner @commands -Spec $invalid -BuildOnly
        throw 'Unexpected discovery scope accepted.'
    } catch {
        if ($_.Exception.Message -cne 'Discovery only accepts inspect.') { throw }
        $invalid
    }
}

$invalidRows = [ordered]@{
    nullEntry = @($null)
    extraField = @(@{Scene=1; Extra=2})
    missingScene = @(@{Plain=$true})
    invalidTail = @(@{Scene=0}, @{Scene=10000})
    nonBoolean = @(@{Scene=0; Plain='false'})
}
foreach ($key in $invalidRows.Keys) {
    try {
        $null = & $runner @commands -RunOnly -Cases $invalidRows[$key]
        throw 'Unexpected batch accepted.'
    } catch {
        if ($_.Exception.Message -cne 'Invalid case fields.') { throw }
        $rejections += $key
    }
}

# Compare the same executable with and without a plugin. Keep this oracle outside both binaries.
$expected = @(
    '1 QSlider QDataWidgetMapper 5 1 1 7 4'
    '1 QDial QDataWidgetMapper 8 2 8 2 1'
    '2 QTableView QTableView 5 1 1 7 4'
    '3 QTableView QTableView 5 1 1 7 4'
    '3 QTableView QTableView 7 3 3 5 4'
    '4 QSpinBox QTableView 5 1 1 7 4'
    '4 QSpinBox QTableView 7 3 3 5 4'
    '5 QComboBox QComboBox 10 3 2 3 2'
)
$batch = foreach ($ratio in $Scale) {
    @{ Scene=0; Scale=$ratio; Plain=$true }
    @{ Scene=0; Scale=$ratio; Spec='inspect' }
}
$lines = & $runner @commands -Cases $batch -RunOnly
if ($lines.Count -ne 3 * $Scale.Count) { throw 'Incomplete comparison.' }
$i = 0
$runs = foreach ($ratio in $Scale) {
    $baseline = $lines[$i]
    if ($lines[$i + 2] -cne $baseline) { throw 'Host differs from baseline.' }
    $state = ConvertFrom-Json -InputObject $lines[$i + 2]
    $module = ConvertFrom-Json -InputObject $lines[$i + 1]
    $i += 3
    if ($state.sender -cne 'host' -or $state.qt -cne '5.15.2' -or $state.platform -cne 'offscreen' -or
        $state.scale -ne [double]::Parse($ratio,[Globalization.CultureInfo]::InvariantCulture) -or
        $state.writes -ne 0 -or $state.focusChanges -ne 0 -or -not $state.stable -or
        -not $state.state.focus -or -not $state.state.selection -or $state.state.values.Count -ne 65 -or
        ($state.state.values | Where-Object { $_ -ne 700 } | Measure-Object).Count -ne 0 -or
        ($state.state.drafts -join ',') -cne '915,414' -or ($state.state.editors -join ',') -cne '700,700,700,2') {
        throw 'Host state or environment differs from expected.'
    }
    if ($module.sender -cne 'module' -or $module.spec -cne 'inspect' -or -not $module.startup -or
        $module.mappers -ne 2 -or $module.eventWitnesses -ne 2 -or $module.limited -ne $false -or
        $module.allBindingsKnown -ne $false -or $module.skipped -ne 0 -or $module.unresolved -ne 0) {
        throw 'Unexpected startup observation.'
    }
    $actual = foreach ($e in $module.links) {
        @($e.route, $e.widget, $e.owner, $e.row, $e.column, $e.projectedRow, $e.projectedColumn, $e.depth) -join ' '
    }
    if ($actual.Count -ne $expected.Count -or (Compare-Object $expected $actual -CaseSensitive)) {
        throw 'Unexpected set of discovered relationships.'
    }
    [ordered]@{scale = $ratio; baseline = ConvertFrom-Json -InputObject $baseline; host = $state; module = $module}
}
if ((& $runner @commands -BuildOnly) -cne $identity) { throw 'Products changed during acceptance.' }
[ordered]@{
    artifacts = ConvertFrom-Json -InputObject $identity
    rejected = @($rejections)
    runs = @($runs)
} | ConvertTo-Json -Depth 12 -Compress
