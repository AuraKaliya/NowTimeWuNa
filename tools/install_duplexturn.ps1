[CmdletBinding()]
param([string]$ModelRoot)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'paths.ps1')
if (-not $ModelRoot) { $ModelRoot = Join-Path (Get-NowTimePaths).ModelRoot 'DuplexTurn' }
$project = Split-Path -Parent $PSScriptRoot
$version = 'Nano-2.1'
$revision = '6a27d9c27e9a06edd3d9828b8773257bd5d91732'
$target = Join-Path $ModelRoot $version
$cache = Join-Path $project 'build'
$checksums = @{
    'duplexturn_nano_v21_eou_int8.onnx' = 'c0d57d7ed227ec49001a395ed6bf7702d363c32004f94464c723d950fd54917b'
    'duplexturn_nano_v21_duplex_int8.onnx' = 'ab9b882beb4b1fce0a4a36c80783295e33a72e7589044614bac21c92d415bdd8'
}
New-Item -ItemType Directory -Force -Path $cache,$target | Out-Null
foreach ($file in $checksums.Keys) {
    $path = Join-Path $target $file
    if (Test-Path -LiteralPath $path) {
        if ((Get-FileHash -LiteralPath $path).Hash -eq $checksums[$file]) { continue }
        throw "Different file already installed at $path. Move it aside before reinstalling."
    }
    $url = "https://huggingface.co/neilonix88/DuplexTurn/resolve/$revision/weights/duplexturn-nano/onnx/$file"
    $download = Join-Path $cache "turn-$file.part"
    curl.exe --fail -sS --location --retry 3 --connect-timeout 25 --max-time 240 --output $download $url
    if ($LASTEXITCODE -ne 0) { throw "Download failed for $file ($LASTEXITCODE)" }
    if ((Get-FileHash -LiteralPath $download).Hash -ne $checksums[$file]) {
        throw "Unexpected SHA-256 for $file"
    }
    Move-Item -LiteralPath $download -Destination $path
}
Write-Host "Verified $target"
