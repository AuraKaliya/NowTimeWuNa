# Build a lab-only host first. Bind the opt-in extension to that exact binary and location.
function Build-InputPair([string]$qmake, [string]$project, [string]$exe) {
    $target = Split-Path -Parent $exe
    foreach ($entry in $target,"$target\host","$target\plugin","$target\generic") {
        if ((Test-Path -LiteralPath $entry) -and
            ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Unexpected linked build path.'
        }
        $null = New-Item -ItemType Directory -Path $entry -Force
    }
    if ((Get-ChildItem -LiteralPath $target -Force -Recurse -Attributes ReparsePoint) -or
        (Get-ChildItem -LiteralPath $target -Filter 'Qt5*.dll' -Recurse)) { throw 'Unexpected build tree.' }

    foreach ($part in 'host','plugin') {
        Push-Location -LiteralPath "$target\$part"
        try {
            $config = if ($part -eq 'plugin') { 'CONFIG+=experiment_plugin' } else { 'CONFIG-=experiment_plugin' }
            $log = & $qmake $project $config 2>&1
            if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
            $log = & nmake.exe /NOLOGO 2>&1
            if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
        } finally { Pop-Location }
        if ($part -eq 'host') {
            $sha = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
            $hex = [BitConverter]::ToString([Text.Encoding]::UTF8.GetBytes($exe.Replace('\','/'))).Replace('-','')
            $binding = '#define FIXTURE_PATH "' + $hex + '"' + [Environment]::NewLine + '#define FIXTURE_SHA "' + $sha + '"'
            $header = "$target\plugin\fixture.h"
            if (-not (Test-Path -LiteralPath $header) -or [IO.File]::ReadAllText($header) -cne $binding) {
                [IO.File]::WriteAllText($header, $binding, [Text.Encoding]::ASCII)
            }
        }
    }
    return $sha
}
