# USB bench checklist

Use the canonical [Phase1b/Wearable](firmware/Phase1b/Wearable/) sketch with a locally provisioned Wi-Fi network, certificate pin, and per-device HMAC key. Provision with `-BenchUsbPower` for a synthetic test. Build with Arduino ESP32 4.0.0, the XIAO ESP32S3 target, Hardware CDC, and OPI PSRAM. Use a dedicated synthetic-test SD card. Keep private headers and compiled images out of Git.

1. Record a short tone with D0 open. Send serial `d` at 115200 baud, or jumper D0 to GND. Record clock-sync, status, upload receipt, and throughput. Send `u` to resume synthetic capture with D0 open.
2. On the isolated bench, configure a wrong pin. Dock and verify the board aborts clock sync, intake has zero HTTP requests from the board, and the synthetic SD files remain.
3. Restore the correct pin and configure a different HMAC key. Clock sync should work, signed requests should receive HTTP 401, and SD files should remain active and unquarantined. Reflash the known-good configuration and verify the same queued files receive valid acknowledgments.
4. To test quarantine, put a disposable synthetic segment with a permanent schema or checksum error on the card. Observe three counted terminal responses, at least 60 seconds apart for the same segment. Confirm the segment enters `/sd/wearable/rejected/`, a later valid segment drains, and the radio sleeps. Use a disposable bench device and isolated intake data.
5. Unplug the physical dock during an upload and test bounce shorter than the configured debounce. A sustained release must abort. The device should retain any unacknowledged segment and replay it on the next dock.

## Prior bench evidence

- The canonical build passed clock sync, status, and signed synthetic uploads on Arduino ESP32 4.0.0 with normal CA validation plus exact certificate pin. Clock bootstrap used exact pin verification before setting the clock. Certificate expiry was not fault-injected.
- At 17 dBm, acknowledged synthetic uploads measured approximately 116–257 KiB/s across the observed sizes and positions. A full 9.6 MB PCM segment took approximately 36.5 seconds in one run. No successful 11 dBm run provided a comparable throughput baseline.

## Board A review run, December 2, 2026 at 10:53 PM ET

Tested over USB with a dedicated synthetic microSD, Arduino ESP32 4.0.0, and an isolated TLS/HMAC intake.

| Check | Result |
| --- | --- |
| Incorrect certificate pin | The board refused the pin during clock sync. Intake logged zero HTTP requests. |
| Correct pin and incorrect HMAC key | Clock sync returned 200. One signed status and three segment attempts returned 401 `INVALID_SIGNATURE`. |
| Correct pin and key | Both retained segments from the negative-test boots obtained valid receipts. Intake committed three synthetic segments overall and accepted signed status with a 17 dBm bench override and zero quarantined entries. The two confirmed replays measured 142.1 and 142.3 KiB/s at about -50 dBm RSSI. |
| Local processing | The stub worker stitched all three stored synthetic segments into WAVs. |
| Restore | Reflashed the previous command-triggered 30-second USB mic build, verified it came up idle, and sent no recording command. |

The review firmware reported its 25-second watchdog armed and recorded the reset reason. Intentional watchdog timeout, terminal-rejection quarantine, and physical PGOOD release debounce still need fault injection on hardware.
