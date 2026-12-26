# See tests/README.md for the offline defaults and explicit resource grants.
[CmdletBinding()]
param(
    [string[]]$Feature, [string[]]$Task, [string[]]$Case, [string[]]$Method,
    [switch]$Changed, [string]$Base, [switch]$Full,
    [ValidateRange(0,4)][int]$Level, [ValidateRange(0,4)][int]$MaxLevel, [switch]$Quick,
    [switch]$Desktop, [switch]$Apps, [switch]$Online, [switch]$Device,
    [switch]$Pair, [switch]$Typing, [int]$Budget, [int]$Repeat,
    [switch]$List, [switch]$Details, [switch]$Json, [switch]$PlanOnly,
    [string]$Review, [string]$RetryFailed
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot 'build\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Warning 'Run Setup.ps1 first.'
    exit 2
}
$options = @()
foreach ($name in @('Feature','Task','Case','Method','Base','Level','MaxLevel','Budget','Repeat','Review','RetryFailed')) {
    if ($PSBoundParameters.ContainsKey($name)) {
        $argument = ($name -creplace '([a-z])([A-Z])', '$1-$2').ToLowerInvariant()
        $value = $PSBoundParameters[$name] -join ','
        if ([string]::IsNullOrWhiteSpace($value)) { throw "Empty parameter $name" }
        $options += "--$argument=$value"
    }
}
foreach ($name in @('Changed','Full','Quick','Desktop','Apps','Online','Device','Pair','Typing','List','Details','Json','PlanOnly')) {
    if ($PSBoundParameters[$name]) {
        $options += '--' + ($name -creplace '([a-z])([A-Z])', '$1-$2').ToLowerInvariant()
    }
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $python -B -E -s -X utf8 -m tests.runner.regression @options
    $code = $LASTEXITCODE
} finally { Pop-Location }
exit $code
