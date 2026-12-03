param(
    [string]$Port = 'COM4',
    [int]$Seconds = 90,
    [switch]$Dock,
    [switch]$Undock,
    [switch]$MicTest,
    [switch]$SpeakTestPhrase
)
$ErrorActionPreference = 'Stop'
$serial = [IO.Ports.SerialPort]::new($Port, 115200)
$serial.DtrEnable = $true
$serial.WriteTimeout = 1000
try {
    $serial.Open()
    $start = [Diagnostics.Stopwatch]::StartNew()
    $sent = $false
    $dockSent = $false
    $spoke = $false
    $recent = ''
    if ($SpeakTestPhrase) {
        $voice = New-Object -ComObject SAPI.SpVoice
        $voice.Volume = 75
    }
    while ($start.Elapsed.TotalSeconds -lt $Seconds) {
        if ($MicTest -and !$sent -and $start.Elapsed.TotalSeconds -ge 2) {
            $serial.Write('r')
            $sent = $true
        }
        if ($MicTest -and !$dockSent -and $start.Elapsed.TotalSeconds -ge 20) {
            $serial.Write('d')
            $dockSent = $true
        }
        if (!$sent -and $start.Elapsed.TotalSeconds -ge 8 -and ($Dock -or $Undock)) {
            $serial.Write($(if ($Dock) { 'd' } else { 'u' }))
            $sent = $true
        }
        $chunk = $serial.ReadExisting()
        if ($chunk) {
            Add-Content -LiteralPath "$PSScriptRoot/board-a-serial.log" -Value $chunk -NoNewline
            [Console]::Write($chunk)
            if ($SpeakTestPhrase -and !$spoke) {
                $recent += $chunk
                if ($recent -match 'Recording microphone test:') {
                    $spoke = $true
                    Start-Sleep -Milliseconds 700
                    $voice.Speak('This is the wearable microphone test. The quick brown fox jumps over the lazy dog.') | Out-Null
                }
            }
        }
        Start-Sleep -Milliseconds 100
    }
} finally {
    $serial.Dispose()
}
