# 相对目录始终以项目根目录为基准，避免安装结果随调用位置变化。
function Resolve-NowTimeDirectory([string]$Project, $Value, [string]$Key) {
    if ($Value -isnot [string] -or [string]::IsNullOrWhiteSpace($Value)) {
        throw "Missing or invalid $Key in the NowTime paths file."
    }
    if ($Value -match '^[a-z]:($|[^\\/])|^[\\/](?![\\/])') {
        throw "Use a fully qualified or project-relative path for $Key."
    }
    if (-not [IO.Path]::IsPathRooted($Value)) { $Value = Join-Path $Project $Value }
    return [IO.Path]::GetFullPath($Value)
}

# 与 nowtime/paths.py 共用入口。外置的虚拟环境和安装缓存按项目归类。
function Get-NowTimePaths([string]$Project = (Split-Path -Parent $PSScriptRoot)) {
    $source = Join-Path $Project 'data\paths.json'
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        $source = Join-Path $Project 'paths.default.json'
    }
    $config = Get-Content -LiteralPath $source -Raw -Encoding UTF8 | ConvertFrom-Json
    $models = Resolve-NowTimeDirectory $Project $config.model_root 'model_root'
    $library = Resolve-NowTimeDirectory $Project $config.library_root 'library_root'
    $build = Join-Path $Project 'build'
    $envRoot = $build
    $cache = $build
    if ($library.TrimEnd('\') -ne $build) {
        $envRoot = Join-Path $library 'NowTime'
        $cache = Join-Path $envRoot 'cache'
    }
    return [pscustomobject]@{
        ModelRoot = $models
        LibraryRoot = $library
        Build = $build
        EnvironmentRoot = $envRoot
        Cache = $cache
    }
}

# 保留启动器和测试脚本使用的入口，已有目录或指向别处的联接不自动替换。
function Initialize-NowTimeVenv($Paths, [string]$Name) {
    $entry = Join-Path $Paths.Build $Name
    $target = Join-Path $Paths.EnvironmentRoot $Name
    New-Item -ItemType Directory -Force -Path $Paths.Build | Out-Null
    $current = Get-Item -LiteralPath $entry -Force -ErrorAction SilentlyContinue
    if ($current) {
        $actual = $current.FullName
        if ($current.LinkType) { $actual = [string]$current.Target }
        if (-not $current.PSIsContainer -or $actual -ne $target) {
            throw "Existing $entry does not match $target. Keep a backup and move the previous entry aside before changing library_root."
        }
    } elseif ($entry -ne $target) {
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        New-Item -ItemType Junction -Path $entry -Target $target | Out-Null
    }
    return $target
}
