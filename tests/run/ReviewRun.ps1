[CmdletBinding()]
param([Parameter(Mandatory)][string]$Run, [string]$Python, [string]$OutputDirectory)
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Python) { $Python = Join-Path $root 'build\venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { Write-Warning 'Supply -Python or run Setup.ps1 first.'; exit 2 }
$Python = (Resolve-Path -LiteralPath $Python).Path
$options = @('--review', $Run)
if ($OutputDirectory) { $options += @('--output', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)) }
Push-Location -LiteralPath $root
try {
    & $Python -B -E -s -X utf8 -m tests.runner @options
    $code = $LASTEXITCODE
} finally { Pop-Location }
exit $code
