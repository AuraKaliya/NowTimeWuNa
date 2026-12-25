# Only an explicit Open starts the local child session.
param([ValidateSet('Check', 'Build', 'Open')][string]$Mode = 'Check')
$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot '..\..\build'
$env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
$exe = Join-Path $build 'NowTimeWorkspace.exe'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $csc /nologo /codepage:65001 /target:exe "/out:$exe" /reference:Microsoft.CSharp.dll /reference:System.Windows.Forms.dll /reference:System.Drawing.dll (Join-Path $PSScriptRoot 'Workspace.cs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
switch ($Mode) {
    'Build' { Write-Output 'Workspace compiled.'; exit 0 }
    'Check' { & $exe }
    'Open'  { & $exe --open }
    default { exit 2 }
}
exit $LASTEXITCODE
