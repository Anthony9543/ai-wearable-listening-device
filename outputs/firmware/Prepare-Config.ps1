#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$WifiSsid,
    [string]$ServerIp = '192.168.50.215',
    [ValidateSet(8,20,28,34,44,52,60,68,74,76,78)][int]$WifiTxPowerQuarterDbm = 78,
    [switch]$Phase1b,
    [switch]$TlsPinOnly,
    [switch]$DockActiveHigh,
    [switch]$OpenNetwork,
    [switch]$SyntheticHttp,
    [switch]$BenchUsbPower,
    [switch]$BenchUsbMicrophone,
    [switch]$BatterySense,
    [switch]$PcmCodec,
    [ValidateSet(8,20,28,34,44,52,60,68,74,76,78)][int]$BenchWifiTxPowerQuarterDbm = 68,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')][string]$DeviceId = 'xiao-01',
    [switch]$EnableMicrophone
)

$ErrorActionPreference = 'Stop'
if ($SyntheticHttp -and $EnableMicrophone) {
    throw 'Microphone capture requires pinned HTTPS and HMAC.'
}
if ($BenchUsbMicrophone -and -not $BenchUsbPower) {
    throw 'The timed microphone test requires -BenchUsbPower.'
}
if ($BenchUsbPower -and ($SyntheticHttp -or $DockActiveHigh -or $DeviceId -cnotmatch '^xiao-[0-9a-f]{12}$')) {
    throw 'USB bench requires TLS/HMAC, active-low D0, and a MAC-derived device ID.'
}
if ($BenchUsbPower -and $EnableMicrophone -and -not $BenchUsbMicrophone) {
    throw 'Use -BenchUsbMicrophone to select the timed microphone test.'
}
if ($BatterySense -and ($BenchUsbPower -or $SyntheticHttp)) {
    throw 'Battery sensing is only available for production.'
}
$ip = $null
if (-not [Net.IPAddress]::TryParse($ServerIp, [ref]$ip) -or
    $ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
    $ip.ToString() -cne $ServerIp) {
    throw 'Enter the PC LAN IPv4 address in dotted-decimal notation.'
}
if ([Text.Encoding]::UTF8.GetByteCount($WifiSsid) -notin (1..32)) {
    throw 'The Wi-Fi SSID must contain 1 to 32 UTF-8 bytes.'
}

function ConvertTo-CppString([string]$Text) {
    if ($Text -match '[\x00-\x1F\x7F]') { throw 'Control characters are unsupported in this setting.' }
    return '"' + $Text.Replace('\', '\\').Replace('"', '\"') + '"'
}

$workspace = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$private = Join-Path $workspace 'work/wearable-private'
if (-not (Test-Path -LiteralPath $private -PathType Container)) {
    throw 'The private staging directory is missing. See the firmware README.'
}
$certificate = $null
$pinToken = ''
$signingKey = ''
if (-not $SyntheticHttp) {
    $certificatePath = Join-Path $private 'server-cert.pem'
    $certificate = (Get-Content -LiteralPath $certificatePath -Raw).Trim()
    $certificateCheck = & openssl x509 -in $certificatePath -noout -checkip $ServerIp
    if ($LASTEXITCODE -ne 0 -or ($certificateCheck -join ' ') -notlike '*does match*') {
        throw 'The staged TLS certificate must cover the configured PC IPv4 address.'
    }
    $fingerprint = & openssl x509 -in $certificatePath -noout -sha256 -fingerprint
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read TLS certificate fingerprint.' }
    $pinToken = ($fingerprint -split '=')[1].Replace(':', '').ToLowerInvariant()
    $keys = Get-Content -LiteralPath (Join-Path $private 'hmac-keys.json') -Raw | ConvertFrom-Json -AsHashtable
    $signingKey = $keys[$DeviceId]
    if ($pinToken -cnotmatch '^[0-9a-f]{64}$' -or $signingKey -notmatch '^[0-9a-fA-F]{64}$') {
        throw "Invalid certificate fingerprint or missing HMAC key for $DeviceId."
    }
}

$password = ''
if (-not $OpenNetwork) {
    $password = Read-Host -Prompt 'Wi-Fi password' -MaskInput
    if ($password.Length -lt 8 -or $password.Length -gt 63) { throw 'Enter the 8–63 character Wi-Fi passphrase.' }
}
$wifiLiteral = ConvertTo-CppString $WifiSsid
$passwordLiteral = ConvertTo-CppString $password
$hostLiteral = ConvertTo-CppString $ServerIp
$certLiteral = '""'
if ($certificate) { $certLiteral = 'R"PC_CERT(' + $certificate + ')PC_CERT"' }
$tlsLiteral = (-not $SyntheticHttp.IsPresent).ToString().ToLowerInvariant()
$syntheticBench = $SyntheticHttp -or ($BenchUsbPower -and -not $BenchUsbMicrophone)
$pinOnlyLiteral = $TlsPinOnly.IsPresent.ToString().ToLowerInvariant()
$dockActiveLowLiteral = (-not $DockActiveHigh.IsPresent).ToString().ToLowerInvariant()
$variant = if ($SyntheticHttp) { 'phase1b-bench-http' } else { 'phase1b-microphone-tls' }
if ($BenchUsbPower) {
    $variant = if ($BenchUsbMicrophone) { "usb-mic-bench-$DeviceId" } else { "usb-bench-$DeviceId" }
}
$sketch = Join-Path $private "$variant/Wearable"
New-Item -Path $sketch -ItemType Directory -Force | Out-Null
$source = 'Phase1b/Wearable'
foreach ($name in @('Wearable.ino', 'Upload.h', 'Upload.cpp', 'CapturePolicy.h', 'SpeechScore.h', 'ImaAdpcm.h', 'Config.example.h')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "$source/$name") -Destination $sketch
}
@"
#pragma once
#define BENCH_USB_POWER $(if ($BenchUsbPower) { 1 } else { 0 })
#define BENCH_USB_MIC_TEST $(if ($BenchUsbMicrophone) { 1 } else { 0 })
#define BENCH_SYNTHETIC_PCM $(if ($syntheticBench) { 1 } else { 0 })
#define WEARABLE_PCM_CODEC $(if ($PcmCodec) { 1 } else { 0 })
#define WEARABLE_BATTERY_SENSE $(if ($BatterySense) { 1 } else { 0 })
#define BENCH_WIFI_TX_QUARTER_DBM $BenchWifiTxPowerQuarterDbm
namespace Config {
inline constexpr char deviceId[] = "$DeviceId";
inline constexpr char wifiSsid[] = $wifiLiteral;
inline constexpr char wifiPassword[] = $passwordLiteral;
inline constexpr char serverHost[] = $hostLiteral;
inline constexpr unsigned serverPort = 8765;
inline constexpr bool useTls = $tlsLiteral;
inline constexpr bool tlsPinOnly = $pinOnlyLiteral;
inline constexpr int chgPin = 6;
inline constexpr bool chgActiveLow = true;
inline constexpr char serverCertificate[] = $certLiteral;
inline constexpr char certificateSha256[] = "$pinToken";
inline constexpr char hmacKey[] = "$signingKey";
inline constexpr int dockPin = 1;
inline constexpr bool dockActiveLow = $dockActiveLowLiteral;
inline constexpr int bookmarkPin = 2;
inline constexpr int statusLedPin = 4;
inline constexpr int wifiTxPowerQuarterDbm = $WifiTxPowerQuarterDbm;
}
"@ | Set-Content -LiteralPath (Join-Path $sketch 'Config.h') -Encoding utf8NoBOM
'Config.h' | Set-Content -LiteralPath (Join-Path $sketch '.gitignore') -Encoding utf8NoBOM
Write-Output $sketch

