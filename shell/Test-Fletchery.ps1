# Checks the window's own rules without opening it: loads the built Fletchery.exe and asks which links it would open.
#   powershell -NoProfile -ExecutionPolicy Bypass -File shell\Test-Fletchery.ps1      (after Build-Fletchery.ps1)
$ErrorActionPreference = 'Stop'
$Exe = Join-Path $PSScriptRoot 'bin\Fletchery.exe'
if (-not (Test-Path $Exe)) { throw "Build it first: $Exe is missing" }
$Assembly = [Reflection.Assembly]::LoadFrom($Exe)
$Web = $Assembly.GetType('Links').GetMethod('Web', [Reflection.BindingFlags]'NonPublic,Static')
function Get-Opened([string]$Address) { $Web.Invoke($null, @($Address)) }

$Failed = 0
$SettingsType = $Assembly.GetType('Settings')
$BackendType = $Assembly.GetType('Backend')
$Managed = [Activator]::CreateInstance($SettingsType, $true)
$Managed.Managed = $true
$Managed.Port = 1   # no backend answers here
$Ctor = $BackendType.GetConstructor([Reflection.BindingFlags]'Instance,Public,NonPublic', $null, @($SettingsType), $null)
$Backend = $Ctor.Invoke(@($Managed))
$Backend.EnsureRunning()
if ($Backend.LastError -ne '') { Write-Host "FAIL managed startup shows an error: $($Backend.LastError)"; $Failed++ }
$WaitMethod = $BackendType.GetMethod('ManagedWait', [Reflection.BindingFlags]'NonPublic,Static')
if ($WaitMethod.Invoke($null, @([TimeSpan]::FromSeconds(179))) -ne '') { Write-Host 'FAIL managed startup stops saying Starting before 3 minutes'; $Failed++ }
if (-not ([string]$WaitMethod.Invoke($null, @([TimeSpan]::FromMinutes(3)))).StartsWith('Waiting for the Fletchery backend')) {
    Write-Host 'FAIL managed startup gives no hint after 3 minutes'; $Failed++
}

foreach ($Good in 'https://github.com/example/harbor/pull/1', 'HTTPS://example.com/a?b=c#d') {
    if (-not (Get-Opened $Good)) { Write-Host "FAIL should open: $Good"; $Failed++ }
}
foreach ($Bad in '', 'http://example.com/', 'file:///C:/Windows/System32/calc.exe', 'C:\Windows\System32\calc.exe', '\\server\share\x.exe',
                 'ms-settings:about', 'javascript:alert(1)', 'https:', '//example.com/x', 'https://user:pass@example.com/', 'calc.exe') {
    if ($null -ne (Get-Opened $Bad)) { Write-Host "FAIL must not open: $Bad"; $Failed++ }
}
if ($Failed) { exit 1 }
Write-Host 'PASS only https links leave the window'
