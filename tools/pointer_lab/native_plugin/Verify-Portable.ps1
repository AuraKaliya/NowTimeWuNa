# Capture the single-lane path and all primary baselines in separate uninstrumented processes.
[CmdletBinding()]
param(
    [string]$QtRoot = $env:NOWTIME_QT5_ROOT,
    [ValidateSet('1','1.25','1.5','2')][string]$Scale = '1',
    [ValidateRange(0,99)][int]$Scene = 0,
    [Parameter(Mandatory)][ValidatePattern('\A[0-9a-fA-F]{64}\z')][string]$ModuleHash
)
$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot 'Build.ps1'
$python = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build\venv\Scripts\python.exe").Path
$params = @{ QtRoot=$QtRoot; Mode='Portable'; Scene=$Scene; Scale=$Scale }
$artifacts = (& $build @params -BuildOnly -ModuleHash $ModuleHash) | ConvertFrom-Json
$reference = (& $build @params -Reference -RunOnly) | ConvertFrom-Json
if ($artifacts.module -ne $ModuleHash -or $reference.kind -cne 'reference' -or
    $reference.paths.Count -ne 3) { throw 'Incorrect host or reference geometry.' }
$paths = $reference.paths + @($reference.backup)
$baselines = [ordered]@{}
foreach ($change in 'none','restore','rebind') {
    $baselines[$change] = (& $build @params -RunOnly -Plain -Change $change) | ConvertFrom-Json
}

# The source authority contains geometry, source index and action, never a desired value.
$plans = @(
    @{name='publish'; order=0,1,2; actions=0,0,0}
    @{name='backward'; order=2,1,0; actions=1,0,1}
    @{name='mixed'; order=1,2,0; actions=0,1,2}
    @{name='preview'; order=2,0; actions=2,2}
    @{name='restore'; order=0,2,1; actions=0,0,0}
    @{name='rebind'; order=0,2,1; actions=0,0,0}
    @{name='duplicate'; order=1,2,1; actions=0,0,0}
    @{name='wrongCell'; order=0,2,1; actions=0,0,0}
    @{name='mixedOrigin'; order=0,3; actions=0,0}
)
$cases = foreach ($plan in $plans) {
    $change = if ($plan.name -in 'restore','rebind') { $plan.name } else { 'none' }
    $fields = foreach ($i in 0..($plan.order.Count-1)) {
        $path = $paths[$plan.order[$i]]
        $cell = $path.cell
        if ($plan.name -eq 'wrongCell' -and $i -eq 1) {
            $cell = @((($cell[0]+1) % $baselines.none.initial.Count), $cell[1])
        }
        $path.start + $path.end + $cell + @($plan.actions[$i])
    }
    $spec = 'series-' + ($fields -join '-')
    $pair = @(& $build @params -RunOnly -Change $change -ModuleHash $ModuleHash -Spec $spec |
        ForEach-Object { $_ | ConvertFrom-Json })
    if ($pair.Count -ne 2) { throw 'Incomplete series.' }
    [ordered]@{name=$plan.name; grant=$spec; change=$change; order=$plan.order; actions=$plan.actions
        host=($pair | Where-Object kind -CEQ 'portable')
        plugin=($pair | Where-Object kind -CEQ 'series')}
}
$record = [ordered]@{
    platform='offscreen'; artifacts=$artifacts; scene=$Scene; scale=$Scale
    reference=$reference; baselines=$baselines; cases=@($cases)
}
$record | ConvertTo-Json -Depth 20 -Compress | & $python -B -E -s -X utf8 "$PSScriptRoot\verify_portable.py"
if ($LASTEXITCODE) { throw 'Portable host comparison failed.' }
