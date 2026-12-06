#pragma once

// Active only with BENCH_USB_POWER. Quarter-dBm units, 68 = 17 dBm.
#define BENCH_WIFI_TX_QUARTER_DBM 68
// Physical dock release must remain inactive for this many milliseconds.
#define DOCK_RELEASE_DEBOUNCE_MS 2000

namespace Config {
inline constexpr char deviceId[] = "xiao-01";
inline constexpr char wifiSsid[] = "";
inline constexpr char wifiPassword[] = "";
inline constexpr char serverHost[] = "";
inline constexpr unsigned serverPort = 8765;

inline constexpr bool useTls = false;
inline constexpr bool tlsPinOnly = false;
inline constexpr int chgPin = 6;
inline constexpr bool chgActiveLow = true;
inline constexpr char serverCertificate[] = "";
inline constexpr char certificateSha256[] = "";  // 64 lowercase hex chars, DER
inline constexpr char hmacKey[] = "";             // 64 hex chars, 32 decoded bytes

// D0 / GPIO1. LOW means valid input power on a qualified 3.3 V PGOOD signal.
// D1 / GPIO2, active-low button. Set to -1 to disable.
// D3 / GPIO4, active-high external LED through 1 kΩ.
inline constexpr int dockPin = 1;
inline constexpr bool dockActiveLow = true;
inline constexpr int bookmarkPin = 2;
inline constexpr int statusLedPin = 4;
inline constexpr int wifiTxPowerQuarterDbm = 78;  // Production default, 19.5 dBm. Persisted settings can replace it.
}

