[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'Install the Windows .NET Framework 4.x compiler before building NowTime.'
}
$source = Join-Path $PSScriptRoot 'Launcher.cs'
$icon = Join-Path $root 'assets\nowtime.ico'
$target = Join-Path $root 'NowTime.exe'
$buildTemp = Join-Path $root 'build\tmp'
New-Item -ItemType Directory -Force -Path $buildTemp | Out-Null
$beforeTemp, $beforeTmp = $env:TEMP, $env:TMP
try {
    $env:TEMP = $env:TMP = $buildTemp
    $params = @('/nologo', '/utf8output', '/codepage:65001', '/target:winexe', '/platform:x64',
                '/optimize+', '/reference:System.Windows.Forms.dll', "/out:$target")
    if (Test-Path -LiteralPath $icon -PathType Leaf) { $params += "/win32icon:$icon" }
    & $compiler @params $source
    if ($LASTEXITCODE -ne 0) { throw "Launcher compilation failed ($LASTEXITCODE)." }
    Write-Host "Built $target"
}
finally {
    $env:TEMP, $env:TMP = $beforeTemp, $beforeTmp
}

