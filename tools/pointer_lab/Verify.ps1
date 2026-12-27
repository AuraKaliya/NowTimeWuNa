# Opt-in comparison. Host experiments require only the Qt 5 development SDK. Never load this code into the desktop client.
[CmdletBinding()]
param(
    [string]$Qt5Root = $env:NOWTIME_QT5_ROOT,
    [string]$Qt6Root = $env:NOWTIME_QT6_ROOT,
    [switch]$HostsOnly,
    [switch]$PassThru
)
$ErrorActionPreference = 'Stop'
if (-not $Qt5Root -or (-not $HostsOnly -and -not $Qt6Root)) {
    throw 'Provide -Qt5Root and, unless using -HostsOnly, -Qt6Root.'
}
$root = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..").Path
$python = "$root\build\venv\Scripts\python.exe"
$saved = @{}
foreach ($name in 'TEMP','TMP','QT_QPA_PLATFORM','QT_OPENGL','QT_SCALE_FACTOR','QT_SCREEN_SCALE_FACTORS') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}

# Separate processes for each scale and API. A missing or invalid control fails the whole run.
function Invoke-CanvasProbe([string]$Module) {
    $raw = & $python -B -E -s -X utf8 -m "tools.pointer_lab.$Module"
    if ($LASTEXITCODE) { throw "$Module failed ($LASTEXITCODE)." }
    return ($raw | ConvertFrom-Json)
}

Push-Location -LiteralPath $root
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Path "$root\build\tmp" -Force).FullName
    $env:QT_QPA_PLATFORM = 'offscreen'
    $env:QT_OPENGL = 'software'
    $env:QT_SCREEN_SCALE_FACTORS = $null
    if (-not $HostsOnly) { $null = & "$PSScriptRoot\native6\Build.ps1" -QtRoot $Qt6Root }
    foreach ($scale in '1','1.25','1.5','2') {
        $env:QT_SCALE_FACTOR = $scale
        if ($HostsOnly) {
            $plugin = (& "$PSScriptRoot\qt_plugin\Probe.ps1" -QtRoot $Qt5Root) | ConvertFrom-Json
            $designer = (& "$PSScriptRoot\designer\Probe.ps1" -QtRoot $Qt5Root) | ConvertFrom-Json
            $handle = Invoke-CanvasProbe 'handle_probe'
            $watch = Invoke-CanvasProbe 'scene_watch_probe'
            $text = Invoke-CanvasProbe 'text_probe'
            foreach ($row in $plugin,$designer,$handle,$watch,$text) {
                if ($row.platform -ne 'offscreen' -or $row.scale -ne [double]$scale) { throw "Scale mismatch $scale." }
            }
            $watched = ($watch.dual.PSObject.Properties.Value | Measure-Object -Sum).Sum
            $restored = @($watch.restored.PSObject.Properties.Value | Where-Object { $_ -eq 'region' }).Count
            if ($watched -ne 32 -or $restored -ne 45 -or $watch.history.Count -ne 8 -or
                ($watch.queued_control -join ',') -ne 'change,same,region' -or
                ($watch.replay -join ',') -ne 'region,region' -or $watch.boundary.unrelated -ne 'committed' -or
                $watch.lifetime.scene -ne 'closed' -or $watch.lifetime.nested -ne 'revoked') {
                throw 'Incomplete scene update experiment.'
            }
            $moves = ($handle.cases.PSObject.Properties.Value | Measure-Object -Sum).Sum
            $edits = ($text.widgets.PSObject.Properties.Value.edits | Measure-Object -Sum).Sum
            if (-not $plugin.verified -or $plugin.canvas.enabled.Count -ne 84 -or
                $plugin.models.enabled.Count -ne 64 -or $plugin.drags.enabled.Count -ne 6 -or
                $plugin.lifetimes.enabled.Count -ne 10 -or $plugin.refreshes.enabled.Count -ne 8 -or
                $plugin.reversals.enabled.Count -ne 12 -or $designer.trials.Count -ne 8 -or $designer.guards.Count -ne 6 -or
                -not $designer.input.verified -or $designer.input.enabled.Count -ne 66 -or
                $designer.property_commands.Count -ne 16 -or -not $designer.boundary.takeover_preserved -or
                $designer.boundary.property_disabled -ne 0 -or $designer.boundary.reentry_blocked -ne 3 -or
                ($designer.boundary.property_sequence -join ',') -ne '3,2,1,0,1,2,3' -or
                $designer.boundary.takeover_during_move -ne 'applied_once' -or
                $designer.boundary.takeover_after_publish -ne 'applied_once' -or
                -not $designer.boundary.nested_blocked -or -not $designer.boundary.limit_protected -or
                -not $designer.boundary.separate_step -or $moves -ne 32 -or $edits -ne 12 -or
                $handle.guards.Count -ne 19 -or -not $handle.aba.move.signal_blocked -or
                -not $handle.aba.parent.signal_blocked) {
                throw 'Incomplete host experiment.'
            }
            if ($PassThru) {
                [pscustomobject]@{ Scale = $scale; Plugin = $plugin; Designer = $designer; Handle = $handle; Watch = $watch; Text = $text }
            } else {
                [pscustomobject]@{
                    Scale = $scale
                    PluginControls = $plugin.controls.baseline.Count + $plugin.controls.refused.Count
                    PluginEnabled = $plugin.enabled.Count
                    ModelCases = $plugin.models.enabled.Count
                    CanvasCases = $plugin.canvas.enabled.Count
                    CanvasEdits = @($plugin.canvas.enabled | Where-Object marked).Count
                    CanvasTakeovers = @($plugin.canvas.enabled | Where-Object partial).Count
                    InterleavedDrags = @($plugin.drags.enabled | Where-Object order -ne 'control').Count
                    RebuiltViews = $plugin.lifetimes.enabled.Count
                    RefreshControls = $plugin.refreshes.enabled.Count
                    UndoReentriesChecked = $plugin.reversals.enabled.Count
                    DesignerMoves = $designer.trials.Count
                    DesignerGestures = $designer.input.enabled.Count
                    DesignerPublished = @($designer.input.enabled | Where-Object marked).Count
                    DesignerInterventions = @($designer.input.enabled | Where-Object intervened).Count
                    DesignerMacroControlEmpty = $designer.boundary.empty_macro
                    DesignerCommands = $designer.property_commands.Count
                    HandleMoves = $moves
                    WatchMoves = $watched
                    WatchRestored = $restored
                    TextEdits = $edits
                }
            }
            continue
        }
        $five = (& "$PSScriptRoot\native5\Probe.ps1" -QtRoot $Qt5Root) | ConvertFrom-Json
        $six = Invoke-CanvasProbe 'native_probe'
        $public = Invoke-CanvasProbe 'public_probe'
        $board = Invoke-CanvasProbe 'board_probe'
        foreach ($row in $five,$six,$public,$board) {
            if ($row.platform -ne 'offscreen' -or $row.scale -ne [double]$scale) { throw "Scale mismatch $scale." }
        }
        $tools = $public.layouts.original.passed + $public.layouts.transform.passed + $public.layouts.cross.passed
        $pairs = ($board.matrix.PSObject.Properties.Value | Measure-Object -Sum).Sum
        if ($pairs -ne 64 -or $board.publication.mixed -ne 0 -or $board.publication.publications -ne 3 -or
            $board.conflicts.Count -ne 15 -or $five.independent_selection.move_only.passed -ne 8) {
            throw 'Incomplete selection or transaction comparison.'
        }
        if (-not $five.sdk_verified -or -not $five.verified -or $six.conflicts.Count -ne 13 -or $tools -ne 48) {
            throw 'Incomplete canvas comparison.'
        }
        if ($PassThru) {
            [pscustomobject]@{ Scale = $scale; Native5 = $five; Native6 = $six; Public = $public; Board = $board }
        } else {
            [pscustomobject]@{
                Scale = $scale
                Qt5Control = $five.groups[0].dual_passed
                Qt5Isolated = $five.groups[1].dual_passed
                Qt6Control = $six.routing_only.dual_passed
                Qt6Isolated = $six.isolated.dual_passed
                Qt6Orders = $six.orders.overlap
                Qt6BothMoving = $six.orders.both_moving
                Qt6Conflicts = $six.conflicts.Count
                Qt6PublicTool = $tools
                Qt5SelectionPlain = $five.independent_selection.guarded_plain.passed
                Qt5SelectionCtrl = $five.independent_selection.guarded_ctrl.passed
                Qt5SelectionMove = $five.independent_selection.move_only.passed
                Qt6Board = $pairs
                Qt6MixedReads = $board.publication.mixed
            }
        }
    }
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
}
