param(
    [Parameter(Mandatory)][ipaddress]$ServerIp,
    [Parameter(Mandatory)][string]$PythonExe,
    [ValidateRange(1,65535)][int]$Port = 8765,
    [switch]$AllowLegacySignedUpload
)
$ErrorActionPreference = 'Stop'
$python = (Resolve-Path -LiteralPath $PythonExe).Path
$launcher = Join-Path $PSScriptRoot 'bench-intake.py'

foreach ($listener in Get-NetTCPConnection -LocalAddress $ServerIp.ToString() -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($process.ExecutablePath -eq $python -and $process.CommandLine -like '*bench-intake.py*') {
        exit 0
    }
}

$arguments = '-u -B "' + $launcher + '" --host ' + $ServerIp + ' --port ' + $Port
if ($AllowLegacySignedUpload) { $arguments += ' --allow-legacy-signed-upload' }
$process = Start-Process -FilePath $python -ArgumentList $arguments `
    -WorkingDirectory (Split-Path -Parent $PSScriptRoot) -WindowStyle Hidden -Wait -PassThru `
    -RedirectStandardOutput (Join-Path $PSScriptRoot 'intake-autostart.stdout.log') `
    -RedirectStandardError (Join-Path $PSScriptRoot 'intake-autostart.stderr.log')
exit $process.ExitCode
