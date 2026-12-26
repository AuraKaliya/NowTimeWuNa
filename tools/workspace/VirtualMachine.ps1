# Only register the application ID on an existing Hyper-V host. Never enable features or start VMs.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param([ValidateSet('Check','Register','Unregister')][string]$Mode = 'Check')
$ErrorActionPreference = 'Stop'
$id = '1f0d859c-44fc-4b4c-bc16-6ee4087a7a14'
$label = 'NowTime Workspace'
$base = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Virtualization\GuestCommunicationServices'
if (-not [Environment]::Is64BitProcess) { throw 'Use a 64-bit PowerShell console.' }
$available = Test-Path -LiteralPath $base
if (-not $available -and $Mode -ne 'Check') { throw 'Hyper-V host service registry is unavailable.' }
$path = Join-Path $base $id
$registered = Test-Path -LiteralPath $path
if ($registered) {
    $key = Get-Item -LiteralPath $path
    if ($key.GetValue('ElementName') -cne $label -or $key.GetValueKind('ElementName') -ne 'String') {
        throw 'Service ID conflict. Nothing changed.'
    }
}
function Remove-NowTimeServiceRegistration([switch]$Empty) {
    # Reject modified keys, including a change to the type while waiting for confirmation.
    $parent = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($base.Substring(6), $true)
    if (-not $parent) { throw 'Host service registry is not writable.' }
    try {
        $item = $parent.OpenSubKey($id)
        if (-not $item) { return }
        try {
            if ($item.SubKeyCount -or ($Empty -and $item.ValueCount) -or
                    (-not $Empty -and ($item.ValueCount -ne 1 -or $item.GetValueKind('ElementName') -ne 'String' -or
                        $item.GetValue('ElementName') -cne $label))) {
                throw 'Unexpected service configuration. Nothing removed.'
            }
        } finally {
            $item.Dispose()
        }
        $parent.DeleteSubKey($id, $true)
    } finally {
        $parent.Dispose()
    }
}

if ($Mode -eq 'Register' -and -not $registered -and $PSCmdlet.ShouldProcess($path, 'Register NowTime Workspace')) {
    $null = New-Item -Path $base -Name $id -ErrorAction Stop
    try {
        $null = New-ItemProperty -LiteralPath $path -Name ElementName -Value $label -PropertyType String -ErrorAction Stop
    } catch {
        Remove-NowTimeServiceRegistration -Empty
        throw
    }
}
if ($Mode -eq 'Unregister' -and $registered -and $PSCmdlet.ShouldProcess($path, 'Unregister NowTime Workspace')) {
    Remove-NowTimeServiceRegistration
}
[pscustomobject]@{ HostRegistry = $available; ServiceId = $id; Registered = Test-Path -LiteralPath $path }
