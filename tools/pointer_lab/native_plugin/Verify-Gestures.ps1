# Dedicated Qt 5.15.2 offscreen processes. Results contain only synthetic data and measurements.
[CmdletBinding()]
param(
    [string]$QtRoot = $env:NOWTIME_QT5_ROOT,
    [ValidateSet('1','1.25','1.5','2')][string]$Scale = '1'
)
$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot 'Build.ps1'
$python = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build\venv\Scripts\python.exe").Path
$params = @{ QtRoot=$QtRoot; Mode='Gesture'; Scale=$Scale }
$artifacts = (& $build @params -BuildOnly) | ConvertFrom-Json
$positive = @(foreach ($layer in 0..2) { foreach ($tool in 0..4) { 10*$layer + $tool } })
$negative = @(1..20 | ForEach-Object { if ($_ -eq 18) { 1802 } else { $_*100 } })
$edges = @(2111,2121,2211,2221,2300,2311,2321,2400,2411,2421,2500,2600,2701,2800,2900)
$large = @(3000,3100,3111,3122,3200,3300,3400,3500,3511,3601,3620)
$impact = @(3700,3811,3922,4000,4100,4201,4322,4400,4511,4600,4721,4800,4900,5011,5122,5221,5300)
$scenes = $positive + $negative + $edges + $large + $impact

# Obtain the configured geometry and explicit source grant from an independent plain run.
$plain = @($scenes | ForEach-Object { @{ Scene=[int]$_; Plain=$true } })
$baselines = @(& $build @params -RunOnly -Cases $plain | ForEach-Object { $_ | ConvertFrom-Json })
if ($baselines.Count -ne $scenes.Count) { throw 'Missing baseline.' }
$cases = @(for ($i=0; $i -lt $scenes.Count; $i++) {
    $scene = $scenes[$i]
    $b = $baselines[$i]
    if ($b.kind -cne 'host') { throw 'Invalid baseline.' }
    $policies = if ($scene -lt 100) { @(0,1,2) } else { @(1) }
    foreach ($action in $policies) {
        $numbers = $b.start + $b.end + $b.source + @($action)
        @{ Scene=[int]$scene; Spec='drag-' + ($numbers -join '-') }
    }
})
$cases += @(
    @{ Scene=0; Spec='drag-0-0-0-7-0-1-0' }
    @{ Scene=0; Spec='drag-1-1-1-1-0-1-0' }
    @{ Scene=0; Spec='drag-' + (($baselines[0].start + $baselines[0].end + @(0,2,1)) -join '-') }
    @{ Scene=0; Spec='drag-' + (($baselines[0].start + $baselines[0].end + @(0,1,9)) -join '-') }
)
$observed = @(& $build @params -RunOnly -Cases $cases | ForEach-Object { $_ | ConvertFrom-Json })
if ($observed.Count -ne 2*$cases.Count) { throw 'Missing native result.' }
$reports = @(for ($i=0; $i -lt $cases.Count; $i++) {
    $pair = $observed[(2*$i)..(2*$i+1)]
    [ordered]@{
        scene = $cases[$i].Scene
        grant = $cases[$i].Spec
        host = ($pair | Where-Object kind -CEQ 'host')
        plugin = ($pair | Where-Object kind -CEQ 'gesture')
    }
})
$record = [ordered]@{
    platform='offscreen'
    scale=$Scale
    artifacts=$artifacts
    scenes=$scenes
    baselines=$baselines
    reports=$reports
}
$record | ConvertTo-Json -Depth 18 -Compress | & $python -B -E -s -X utf8 "$PSScriptRoot\verify_gestures.py"
if ($LASTEXITCODE -ne 0) { throw 'Gesture experiment mismatch.' }
