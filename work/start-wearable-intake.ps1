$ErrorActionPreference = 'Stop'
$python = Join-Path $env:APPDATA 'uv/python/cpython-3.11.15-windows-x86_64-none/python.exe'
$launcher = Join-Path $PSScriptRoot 'bench-intake.py'

foreach ($listener in Get-NetTCPConnection -LocalAddress '192.168.50.215' -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($process.ExecutablePath -eq $python -and $process.CommandLine -like '*bench-intake.py*') {
        exit 0
    }
}

$process = Start-Process -FilePath $python -ArgumentList ('-u -B "' + $launcher + '"') `
    -WorkingDirectory (Split-Path -Parent $PSScriptRoot) -WindowStyle Hidden -Wait -PassThru `
    -RedirectStandardOutput (Join-Path $PSScriptRoot 'intake-autostart.stdout.log') `
    -RedirectStandardError (Join-Path $PSScriptRoot 'intake-autostart.stderr.log')
exit $process.ExitCode
