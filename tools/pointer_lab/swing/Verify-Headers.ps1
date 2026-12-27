# 只在自有无头 JVM 中核对 Swing 和 Qt 同一输入轨迹。可选 JDK 不进入产品或默认测试依赖。
[CmdletBinding()]
param([Parameter(Mandatory)][string]$JdkBin)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
$jdk = (Resolve-Path -LiteralPath $JdkBin).Path
$oldTemp, $oldTmp, $oldQt, $oldJdk = $env:TEMP, $env:TMP, $env:QT_QPA_PLATFORM, $env:POINTER_LAB_JDK
Push-Location -LiteralPath $root
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Force -Path build/tmp).FullName
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:POINTER_LAB_JDK = $jdk
    $out = (New-Item -ItemType Directory -Force -Path build/pointer-lab-swing).FullName
    & "$jdk/javac.exe" '-J-Djava.awt.headless=true' "-J-Djava.io.tmpdir=$env:TEMP" '-J-XX:-UsePerfData' `
        -Xlint:all -Werror -encoding UTF-8 -d $out tools/pointer_lab/swing/HeaderPort.java
    if ($LASTEXITCODE) { throw 'Swing 表头实验编译失败' }

    # 在同一版本的调度器上重新执行两份输入，反例的具体错误结果依框架而异。
    $python = Join-Path $root 'build/venv/Scripts/python.exe'
    $runner = @('-B','-E','-s','-X','utf8','-m','tools.pointer_lab.interaction_probe')
    $a = & $python @runner --swing
    if ($LASTEXITCODE) { throw 'Swing 无头验证失败' }
    $b = & $python @runner
    if ($LASTEXITCODE) { throw 'Qt 离屏验证失败' }
    $s = ($a | ConvertFrom-Json).header
    $q = ($b | ConvertFrom-Json).header
    $paths = @('orders','trail','renew','layout','burst')
    foreach ($field in $paths) {
        if (($s.$field | ConvertTo-Json -Depth 8 -Compress) -cne ($q.$field | ConvertTo-Json -Depth 8 -Compress)) {
            throw "跨框架结果不同 $field"
        }
    }
    foreach ($order in 'peer_first','user_first') {
        if (($s.examples.$order | ConvertTo-Json -Depth 8 -Compress) -cne
            ($q.examples.$order | ConvertTo-Json -Depth 8 -Compress)) { throw "逐帧记录不同 $order" }
    }
    foreach ($guard in $s.guards.PSObject.Properties) {
        $name = if ($guard.Name -eq 'reset') { 'destroy' } else { $guard.Name }
        if ($q.guards.$name -cne $guard.Value) { throw "接管与释放判据不同 $name" }
    }
    [pscustomobject]@{ QtOrders=$q.orders; SwingOrders=$s.orders; Continuous=$q.trail.Count
        Guards=$s.guards.PSObject.Properties.Name.Count; Matched=$true }
} finally {
    Pop-Location
    $env:TEMP, $env:TMP, $env:QT_QPA_PLATFORM, $env:POINTER_LAB_JDK = $oldTemp, $oldTmp, $oldQt, $oldJdk
}
