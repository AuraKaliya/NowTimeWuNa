[CmdletBinding()]
param(
    [string]$Case,
    [ValidateSet('Offline', 'Desktop', 'RealApps', 'Device', 'Online')][string]$Scope = 'Offline',
    [switch]$PlanOnly,
    [string]$Python,
    [string]$OutputDirectory
)
& (Join-Path $PSScriptRoot 'RunAll.ps1') -Category providers @PSBoundParameters
exit $LASTEXITCODE
