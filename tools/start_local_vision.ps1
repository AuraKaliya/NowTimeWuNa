[CmdletBinding()]
param([switch]$Check, [string]$LibraryRoot, [string]$ModelRoot)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project 'build\venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Run Setup.ps1 first.' }
$options = @()
if ($LibraryRoot) { $options += @('--library-root', $LibraryRoot) }
if ($ModelRoot) { $options += @('--model-root', $ModelRoot) }
if ($Check) { $options += '--check' }
$previousTemp = $env:TEMP
$previousTmp = $env:TMP
try {
    $env:TEMP = $env:TMP = Join-Path $project 'build\tmp'
    New-Item -ItemType Directory -Force -Path $env:TMP | Out-Null
    & $python -B -X utf8 (Join-Path $PSScriptRoot 'vision\local_vision.py') @options
    if ($LASTEXITCODE) { throw "Local vision service exited ($LASTEXITCODE)" }
} finally {
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
}
