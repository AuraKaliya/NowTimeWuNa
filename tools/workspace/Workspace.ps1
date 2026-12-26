# Build and Check never create an interactive client. Only the host uses --managed with pipes.
[CmdletBinding(SupportsShouldProcess)]
param([ValidateSet('Check', 'Build', 'Open', 'Enable', 'Disable')][string]$Mode = 'Check')
$ErrorActionPreference = 'Stop'
if ($Mode -in 'Enable','Disable' -and -not $PSCmdlet.ShouldProcess('Windows local child sessions', $Mode)) { exit 0 }
$build = Join-Path $PSScriptRoot '..\..\build'
$env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
$exe = Join-Path $build 'NowTimeWorkspace.exe'
$source = Join-Path $PSScriptRoot 'Workspace.cs'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) {
    throw 'The Windows .NET Framework x64 C# compiler is required.'
}
& $csc /nologo /codepage:65001 /utf8output /warnaserror+ /platform:x64 /target:exe "/out:$exe" /reference:Microsoft.CSharp.dll /reference:System.Windows.Forms.dll /reference:System.Drawing.dll $source
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
switch ($Mode) {
    'Build' { Write-Output 'Workspace compiled.'; exit 0 }
    'Check' { & $exe }
    'Open'  { & $exe --open }
    'Enable' { & $exe --enable-child-sessions }
    'Disable' { & $exe --disable-child-sessions }
    default { exit 2 }
}
exit $LASTEXITCODE
