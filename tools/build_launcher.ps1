[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [ValidateRange(0, 65534)][int]$BuildNumber = 0
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'Install the Windows .NET Framework 4.x compiler before building NowTime.'
}
$source = Join-Path $PSScriptRoot 'launcher\Launcher.cs'
$icon = Join-Path $root 'assets\nowtime.ico'
$version = (Get-Content -LiteralPath (Join-Path $root 'VERSION') -Raw -Encoding UTF8).Trim()
if ($version -cnotmatch '^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$') {
    throw 'VERSION must contain three decimal fields.'
}
foreach ($part in $version.Split('.')) {
    if ([int]$part -gt 65534) { throw 'VERSION exceeds the assembly version range.' }
}
if (-not $OutputDirectory) { $OutputDirectory = $root }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$target = Join-Path (Resolve-Path -LiteralPath $OutputDirectory).Path 'NowTime.exe'
$buildTemp = Join-Path $root 'build\tmp'
New-Item -ItemType Directory -Force -Path $buildTemp | Out-Null
$metadata = Join-Path $buildTemp ("Version-{0}.cs" -f [guid]::NewGuid().ToString('N'))
$display = if ($version -eq '0.0.0' -or $BuildNumber -eq 0) { "$version-dev" } else { $version }
$beforeTemp, $beforeTmp = $env:TEMP, $env:TMP
try {
    $env:TEMP = $env:TMP = $buildTemp
    $params = @('/nologo', '/utf8output', '/codepage:65001', '/target:winexe', '/platform:x64',
                '/optimize+', '/reference:System.Windows.Forms.dll', "/out:$target")
    if (Test-Path -LiteralPath $icon -PathType Leaf) { $params += "/win32icon:$icon" }
    @(
        'using System.Reflection;'
        ('[assembly: AssemblyVersion("{0}.{1}")]' -f $version, $BuildNumber)
        ('[assembly: AssemblyFileVersion("{0}.{1}")]' -f $version, $BuildNumber)
        ('[assembly: AssemblyInformationalVersion("{0}")]' -f $display)
    ) | Set-Content -LiteralPath $metadata -Encoding ASCII
    & $compiler @params $source $metadata
    if ($LASTEXITCODE -ne 0) { throw "Launcher compilation failed ($LASTEXITCODE)." }
    Write-Host "Built $target"
}
finally {
    $env:TEMP, $env:TMP = $beforeTemp, $beforeTmp
    if (Test-Path -LiteralPath $metadata -PathType Leaf) { Remove-Item -LiteralPath $metadata }
}

