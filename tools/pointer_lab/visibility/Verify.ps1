# Standalone software-only study. No installation or modification of the two existing host builds.
[CmdletBinding()]
param(
    [string]$Qt5Root=$env:NOWTIME_QT5_ROOT,
    [string]$Qt6Root=$env:NOWTIME_QT6_ROOT,
    [switch]$BuildOnly,
    [ValidateSet('1','1.25','1.5','2')][string]$Scale='1'
)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..").Path
$base="$repo\build"
$target="$base\pointer-lab-visibility"
$prior="$PSScriptRoot\..\native_plugin"
$src=(Resolve-Path "$PSScriptRoot\..\native_discovery").Path
$tmp="$base\tmp"
$qt5=(Resolve-Path -LiteralPath $Qt5Root).Path
$qt6=(Resolve-Path -LiteralPath $Qt6Root).Path
$runtime6=(Resolve-Path -LiteralPath "$base\venv\Lib\site-packages\PySide6").Path
function Get-DraftSdkHash([string]$sdk, [string]$runtime, [int]$major) {
    # Only public Qt headers, import libraries, tools and the matching offscreen runtime.
    $files = foreach ($dir in 'include\QtCore','include\QtGui','include\QtWidgets','mkspecs\win32-msvc') {
        [IO.Directory]::GetFiles("$sdk\$dir")
    }
    [Array]::Sort($files, [StringComparer]::Ordinal)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $parts = @(foreach ($path in $files) {
            $path.Substring($sdk.Length) + '=' + [Convert]::ToBase64String($sha.ComputeHash([IO.File]::ReadAllBytes($path)))
        })
        foreach ($mod in 'Core','Gui','Widgets') {
            $parts += (Get-FileHash -LiteralPath "$sdk\lib\Qt$major$mod.lib","$runtime\Qt$major$mod.dll").Hash
        }
        if ($major -eq 5) { $parts += (Get-FileHash -LiteralPath "$runtime\moc.exe").Hash }
        $pluginsAt = if ($major -eq 5) { $sdk } else { $runtime }
        $parts += (Get-FileHash -LiteralPath "$pluginsAt\plugins\platforms\qoffscreen.dll").Hash
        [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($parts -join [char]10))).Replace('-', '')
    } finally { $sha.Dispose() }
}
if ((Get-DraftSdkHash $qt5 "$qt5\bin" 5) -ne '4AD9BDB05FA31C07622AB3FC95A664EC4538E2C93352C48D65CB63A07A42668B' -or
    (Get-DraftSdkHash $qt6 $runtime6 6) -ne 'AB10842C309FF2E318B1FD743D2C04F1E0F17DC9C35E7C3DAEC523E91532DBF9') {
    throw 'Mismatched Qt public SDK or offscreen runtime.'
}
foreach ($dir in @($base,$tmp,$target,"$target\generic")) {
    $null=New-Item -ItemType Directory -Path $dir -Force
    if ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked build path.' }
}
foreach ($dir in @($target,"$target\generic")) {
    foreach ($item in Get-ChildItem -Force -LiteralPath $dir) {
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($item.PSIsContainer -and $item.FullName -ne "$target\generic") -or
            ($item.Extension -eq '.dll' -and $item.FullName -ne "$target\generic\draft.dll")) {
            throw 'Unexpected draft build entry.'
        }
    }
}
$hashes=[ordered]@{}
foreach ($kind in 'gesture','portable') {
    $folder="$base\pointer-lab-plugin5\$kind"
    $exe="$folder\$($kind)_host5.exe"
    $stamp=(Get-FileHash -LiteralPath "$prior\Build.ps1","$prior\$($kind)_host.cpp",$exe).Hash
    if ([IO.File]::ReadAllText("$folder\host.validated") -cne ($stamp -join ' ')) {
        throw 'Build the native_plugin hosts first.'
    }
    $hashes[$kind]=$stamp[-1].ToLowerInvariant()
}

$finder=Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs=& $finder -latest -version '[17.0,18.0)' -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'Use the Visual Studio 2022 x64 C++ tools.' }
$vcvars=Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$saved=@{}
foreach ($name in 'TEMP','TMP','INCLUDE','LIB','LIBPATH','PATH','CL','_CL_','LINK','_LINK_') {
    $saved[$name]=[Environment]::GetEnvironmentVariable($name)
}
Push-Location -LiteralPath $target
try {
    $env:TEMP=$env:TMP=$tmp
    $env:CL=$env:_CL_=$env:LINK=$env:_LINK_=$null
    $settings=& $env:ComSpec /d /c ('call "' + $vcvars + '" >nul && set')
    if ($LASTEXITCODE) { throw 'Cannot initialize MSVC.' }
    foreach ($line in $settings) {
        if ($line -match '^(INCLUDE|LIB|LIBPATH|PATH)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1],$Matches[2])
        }
    }
    foreach ($job in 'draft','worker5','worker6') {
        $major=if ($job -eq 'worker6') { 6 } else { 5 }
        $sdk=if ($major -eq 5) { $qt5 } else { $qt6 }
        $inc="$sdk\include"
        $flags=@('/nologo','/std:c++20','/Zc:__cplusplus','/permissive-','/utf-8','/MD','/EHsc','/O2','/W3','/guard:cf',
            '/D_SILENCE_STDEXT_ARR_ITERS_DEPRECATION_WARNING','/DNOMINMAX','/DQT_NO_DEBUG','/DQT_WIDGETS_LIB','/DQT_GUI_LIB',
            '/DQT_CORE_LIB',"/I$inc","/I$sdk\mkspecs\win32-msvc")
        $libs=@()
        foreach ($mod in 'Core','Gui','Widgets') {
            $flags+="/I$inc\Qt$mod"
            $libs+="$sdk\lib\Qt$major$mod.lib"
        }
        $deps=@($PSCommandPath,"$PSScriptRoot\geometry.h")
        if ($job -eq 'draft') {
            $unit="$target\generic\draft.dll"
            $code=@("$PSScriptRoot\draft.cpp","$src\observer.cpp")
            $deps+=@("$PSScriptRoot\draft.json","$src\discovery.h","$prior\primary.h")
            $flags+=@('/LD','/DNOWTIME_NATIVE_PLUGIN',"/I$target","/I$prior","/I$src")
        } else {
            $unit="$target\$job.exe"
            $code=@("$PSScriptRoot\tool.cpp")
            $flags+="/Fo$target\$job.obj"
        }
        $sig=(Get-FileHash -LiteralPath ($deps+$code)).Hash -join ' '
        $stamp="$target\$job.validated"
        if (!(Test-Path -LiteralPath $unit) -or !(Test-Path -LiteralPath $stamp) -or
            [IO.File]::ReadAllText($stamp) -cne "$sig $((Get-FileHash -LiteralPath $unit).Hash)") {
            if ($job -eq 'draft') {
                $log=& "$qt5\bin\moc.exe" "-I$inc" "-I$inc\QtCore" "-I$inc\QtGui" "-I$PSScriptRoot" "$PSScriptRoot\draft.cpp" -o "$target\draft.moc"
                if ($LASTEXITCODE) { throw "Cannot build metadata $log" }
            }
            $log=& cl.exe @flags "/Fe$unit" @code /link /INCREMENTAL:NO /GUARD:CF @libs
            if ($LASTEXITCODE) { throw ($log -join [Environment]::NewLine) }
            [IO.File]::WriteAllText($stamp,"$sig $((Get-FileHash -LiteralPath $unit).Hash)",[Text.Encoding]::ASCII)
        }
        $hashes[$job]=(Get-FileHash -LiteralPath $unit).Hash.ToLowerInvariant()
    }
} finally {
    Pop-Location
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name,$saved[$name]) }
}
if ($BuildOnly) { $hashes|ConvertTo-Json -Compress; return }
$hashes|ConvertTo-Json -Compress | & "$base\venv\Scripts\python.exe" -B -E -s -X utf8 "$PSScriptRoot\verify.py" $qt5 $Scale
if ($LASTEXITCODE) { throw 'Draft comparison failed.' }
