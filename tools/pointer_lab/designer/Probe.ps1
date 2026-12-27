# Development-only library host. Never starts the desktop Designer executable.
[CmdletBinding()]
param([string]$QtRoot = $env:NOWTIME_QT5_ROOT)
$ErrorActionPreference = 'Stop'
if (-not $QtRoot) { throw 'Specify -QtRoot for the Qt 5.15.2 MSVC x64 SDK.' }
$QtRoot = (Resolve-Path -LiteralPath $QtRoot).Path
$build = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..\build").Path
$target = (New-Item -ItemType Directory -Path "$build\pointer-lab-designer" -Force).FullName
$output = "$target\forms.exe"
$qmake = "$QtRoot\bin\qmake.exe"
. "$PSScriptRoot\..\qt_plugin\Build-InputPair.ps1"
$finder = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with x64 C++ is required.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
# The input host has no dependency on the extension. Check delivered events and native state outside it.
function Test-FormInput($data) {
    $edits = 'normal','during','arrows','press','multi','serial','post','saved_pair'
    $modes = $edits + @('key_control','press_control','late','takeover','features','rewind','escape',
        'silent','cover','redo','mixed','save','switch','rebind','target_press','empty','drift',
        'key_held','two_keys','empty_held','returned','renamed','mixed_held','merged','focus_return')
    if (($data.baseline | ConvertTo-Json -Depth 8 -Compress) -cne ($data.refused | ConvertTo-Json -Depth 8 -Compress)) {
        throw 'Unregistered and refused Designer controls differ.'
    }
    foreach ($group in 'baseline','refused','enabled') {
        $enabled = $group -eq 'enabled'
        if ($data[$group].Count -ne 66 -or $data[$group + '_foreign'] -ne 3) { throw "Unexpected input scope $group." }
        foreach ($reverse in $false,$true) {
            $rows = @($data[$group] | Where-Object reverse -eq $reverse)
            if ((($rows.mode | Sort-Object) -join ',') -cne (($modes | Sort-Object) -join ',')) {
                throw "Incomplete form input matrix $group."
            }
            foreach ($row in $rows) {
                $mode = $row.mode
                $change = $enabled -and $mode -in $edits
                $serial = $change -and $mode -eq 'serial'
                $intervention = $change -and $mode -eq 'post'
                $selected = $mode -eq 'target_press' -or $intervention
                $received = if ($enabled -or $mode -in 'key_control','press_control') { 0 } else { 3 }
                $base = [int]($mode -in 'arrows','save','rewind','merged','saved_pair')
                $saved = [int]($base -eq 1 -and $mode -ne 'merged')
                $user = [int]($mode -in 'key_control','during','late','mixed','empty','drift','key_held','empty_held','mixed_held','saved_pair')
                if ($mode -eq 'two_keys') { $user = 2 }
                $published = $base + $user + [int]$change
                $index = $published + [int]$serial + [int]($mode -eq 'arrows')
                $count = $index + [int]($mode -eq 'redo')
                $notices = $user + [int]$change + 2 * [int]($mode -eq 'rewind') + [int]($mode -eq 'merged')
                $dx = [int](($base + $user) -gt 0) + [int]($mode -in 'drift','merged','saved_pair')
                $trace = if ($mode -eq 'redo') { '0,1,0' } else { ('0','1,0,1','2,1,0,1,2','3,2,1,0,1,2,3')[$index] }
                if (-not ($row.ready -and $row.staged -and $row.queued -and $row.history -and $row.hit -and
                           $row.xml -and $row.exact -and $row.selection -and $row.checkpoint -and $row.cleared -and
                           $row.keyboardOnPrimary) -or $row.tool -ne 0 -or $row.focusChanges -ne (2 * [int]($mode -eq 'focus_return')) -or
                    $row.marked -ne $change -or $row.unchanged -eq $change -or $row.received -ne $received -or
                    $row.serial -ne $serial -or $row.intervened -ne $intervention -or $row.targetSelected -ne $selected -or
                    $row.stable -eq $selected -or $row.kept -eq $selected -or
                    ($mode -eq 'takeover' -and $row.selections -lt 1) -or ($change -and $row.identity -ne -1) -or
                    $row.base -ne $base -or $row.prior -ne $base -or $row.clean -ne $saved -or
                    $row.dirty -ne ($index -ne $saved) -or $row.index -ne $index -or $row.count -ne $count -or
                    $row.published -ne $published -or $row.notices -ne $notices -or ($row.trace -join ',') -ne $trace -or
                    $row.dx -ne $dx -or $row.dy -ne [int]($mode -in 'arrows','two_keys') -or
                    ($row.samples.phase -join ',') -ne 'start,down,move,up,published,last') {
                    throw ("Designer input mismatch [$group] " + ($row | Select-Object * -ExcludeProperty samples | ConvertTo-Json -Compress))
                }
            }
        }
    }
    # Compare actual native user positions and selection at six points against an independent process.
    foreach ($item in $data.enabled) {
        $raw = $data.baseline | Where-Object { $_.mode -eq $item.mode -and $_.reverse -eq $item.reverse }
        for ($i = 0; $i -lt 6; ++$i) {
            $now = $item.samples[$i]
            $prior = $raw.samples[$i]
            $takeover = $item.intervened -and $i -ge 4
            $same = $now.owner -eq $prior.owner -and $now.peer -eq $prior.peer -and $now.selected -eq $prior.selected
            if ($now.ax -ne $prior.ax -or $now.ay -ne $prior.ay -or -not $now.focus -or -not $prior.focus -or
                ($same -eq $takeover) -or ($takeover -and -not $now.peer) -or
                (($i -lt 4 -or -not $item.marked) -and ($now.bx -ne $prior.bx -or $now.by -ne $prior.by))) {
                throw "User trajectory mismatch $($item.mode) frame $i."
            }
        }
    }
}

$saved = @{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','QT_QPA_PLATFORM','QT_OPENGL','QT_PLUGIN_PATH',
                 'QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORMTHEME','QT_STYLE_OVERRIDE','QT_QPA_GENERIC_PLUGINS',
                 'QMAKEFEATURES','QMAKESPEC','QT_LOGGING_RULES','HOME','USERPROFILE','APPDATA','LOCALAPPDATA',
                 'QDESIGNERPATH','QT_DESIGNER_PLUGINS','CL','_CL_','LINK','_LINK_') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
foreach ($entry in $build,$target,$output,"$target\forms.obj","$target\Makefile","$target\profile") {
    if ((Test-Path -LiteralPath $entry) -and ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected build path.'
    }
}
if (Get-ChildItem -LiteralPath $target -Filter '*.dll') { throw 'Local runtime override.' }
Push-Location -LiteralPath $target
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$build\tmp" -Force).FullName
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:QT_OPENGL = 'software'
    $env:QT_PLUGIN_PATH = "$QtRoot\plugins"
    $env:QT_QPA_PLATFORM_PLUGIN_PATH = "$QtRoot\plugins\platforms"
    $env:QT_QPA_GENERIC_PLUGINS = $env:QT_QPA_PLATFORMTHEME = $env:QMAKEFEATURES = $env:QMAKESPEC = $null
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:QT_STYLE_OVERRIDE = 'Fusion'
    $env:QT_LOGGING_RULES = 'qt.qpa.*=false'
    $init = & $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
    if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
    foreach ($line in $init) {
        if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
    }
    $env:Path = "$QtRoot\bin;$env:Path"
    if ((& $qmake -query QT_VERSION) -ne '5.15.2' -or
        [IO.Path]::GetFullPath((& $qmake -query QT_INSTALL_BINS)) -ne "$QtRoot\bin") { throw 'Unexpected Qt SDK.' }
    $log = & $qmake "$PSScriptRoot\forms.pro" 2>&1
    if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
    $log = & nmake.exe /NOLOGO forms.exe 2>&1
    if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
    $inputHost = "$target\input\form_input.exe"
    $sha = Build-InputPair $qmake "$PSScriptRoot\input.pro" $inputHost
    $env:QDESIGNERPATH = $env:QT_DESIGNER_PLUGINS = $null
    $env:HOME = $env:USERPROFILE = $env:APPDATA = $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path "$target\profile" -Force).FullName
    $direct = (& $output) | ConvertFrom-Json
    if ($LASTEXITCODE) { throw "Designer host probe failed ($LASTEXITCODE)." }
    $data = [ordered]@{ host_sha256 = $sha }
    foreach ($group in 'baseline','refused','enabled') {
        $raw = switch ($group) {
            baseline { & $inputHost }
            refused { & $inputHost -plugin 'nowtime-lab5:other' }
            enabled { & $inputHost -plugin 'nowtime-lab5:trial' }
        }
        if ($LASTEXITCODE) { throw "Form input fixture failed [$group] ($LASTEXITCODE)." }
        $trial = $raw | ConvertFrom-Json
        if ($trial.platform -ne 'offscreen' -or $trial.qt -ne '5.15.2' -or $trial.scale -ne $direct.scale) {
            throw 'Form input platform mismatch.'
        }
        $data[$group + "_foreign"] = $trial.foreign
        $data[$group] = $trial.cases
    }
    if ((Get-FileHash -LiteralPath $inputHost -Algorithm SHA256).Hash -ne $sha) { throw 'Form host changed.' }
    Test-FormInput $data
    $data.verified = $true
    $direct | Add-Member -NotePropertyName input -NotePropertyValue $data
    $direct | ConvertTo-Json -Depth 12 -Compress
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
