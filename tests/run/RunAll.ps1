[CmdletBinding()]
param(
    [string]$Category,
    [string]$Case,
    [ValidateSet('Offline', 'Desktop', 'RealApps', 'Device', 'Online')][string]$Scope = 'Offline',
    [switch]$PlanOnly,
    [string]$Python,
    [string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Python) { $Python = Join-Path $root 'build\venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { Write-Warning 'Run Setup.ps1 first.'; exit 2 }
$Python = (Resolve-Path -LiteralPath $Python).Path
$options = @('--scope', $Scope)
if ($Category) { $options += @('--category', $Category) }
if ($Case) { $options += @('--case', $Case) }
if ($PlanOnly) { $options += '--plan-only' }
if ($OutputDirectory) { $options += @('--output', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)) }
Push-Location -LiteralPath $root
try {
    & $Python -B -E -s -X utf8 -m tests.runner @options
    $code = $LASTEXITCODE
} finally { Pop-Location }
exit $code
