[CmdletBinding()]
param([string]$ModelRoot)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'paths.ps1')
if (-not $ModelRoot) { $ModelRoot = Join-Path (Get-NowTimePaths).ModelRoot 'SherpaOnnx' }
$project = Split-Path -Parent $PSScriptRoot
$version = 'sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20'
$revision = '98590b7ed6443e77b714204da2757d75e1a642f4'
$target = Join-Path $ModelRoot $version
$cache = Join-Path $project 'build'
$checksums = @{
    'tokens.txt'                       = 'a8e0e4ec53810e433789b54a5c0134a7eaa2ffca595a6334d54c00da858841d3'
    'encoder-epoch-99-avg-1.int8.onnx'  = '8fa764187a261844f859d7143ebaa563af5d10adfece4c18a8f414c88cba2a9b'
    'decoder-epoch-99-avg-1.onnx'       = '2e3b5ec371f8899ee6acd829fd753ba45772df57a91bdf37cde3136354e7db7d'
    'joiner-epoch-99-avg-1.int8.onnx'   = '1ed689c5ed19dbaa725d9d191bb4822b5f4855a39e1ffd28cbc1f340d25b2ee0'
}
New-Item -ItemType Directory -Force -Path $cache,$target | Out-Null
foreach ($file in $checksums.Keys) {
    $path = Join-Path $target $file
    if (Test-Path -LiteralPath $path) {
        if ((Get-FileHash -LiteralPath $path).Hash -eq $checksums[$file]) { continue }
        throw "Different file already installed at $path. Move it aside before reinstalling."
    }
    $url = "https://huggingface.co/csukuangfj/$version/resolve/$revision/$file"
    $download = Join-Path $cache "asr-$file.part"
    curl.exe --proto '=https' --proto-redir '=https' --fail -sS --location --retry 3 --connect-timeout 25 --max-time 1200 --output $download $url
    if ($LASTEXITCODE -ne 0) { throw "Download failed for $file ($LASTEXITCODE)" }
    if ((Get-FileHash -LiteralPath $download).Hash -ne $checksums[$file]) {
        throw "Unexpected SHA-256 for $file"
    }
    Move-Item -LiteralPath $download -Destination $path
}
Write-Host "Verified $target"
