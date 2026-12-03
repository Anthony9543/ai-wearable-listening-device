# XIAO ESP32-S3 Sense firmware

The supported sketch is [Phase1b/Wearable](Phase1b/Wearable/). For a USB-only first flash, use synthetic capture and pass `-BenchUsbPower` when staging. The [archived sketch](archive/DO-NOT-FLASH.md) predates the certificate-digest fix.

## Phase 1b bench variant

### Phase 1c review wiring and bench notes

| Function | Pin | Bench configuration |
| --- | --- | --- |
| PGOOD | D0/GPIO1 | Active low, internal pull-up and planned 3.3 V pull-up. Measure the charger LED-path voltage first. |
| Bookmark and capture toggle | D1/GPIO2 | Active-low button to ground. |
| Status LED | D3/GPIO4 | External active-high LED with series resistor. |
| Battery divider | D4/GPIO5 | Two 10 kΩ resistors. Top at actual charger BAT, midpoint to D4, bottom to shared GND. |
| CHG | D5/GPIO6 | Active low, internal pull-up. Verify the LED path and GPIO voltage before connecting. Set chgPin to -1 to disable. |

Phase 1c uses the ESP-IDF PDM driver with 34 × 480-frame DMA buffers (about one second), up to 8 KiB SD writes, a five-second flush cadence and a 256 KiB free-space reserve. Select PSRAM=opi for this review build. Its DMA buffers remain driver-managed. Serial reports per-segment observed overflow samples, maximum write and sync latency, loop-task stack watermark and minimum free heap after uploads or status. Measure actual SD stalls and dropped samples under bench conditions before accepting microphone use.

The ADC samples while undocked about once per minute, and on demand when a dock report needs an updated estimate. Docked readings carry the under-charge marker. CHG uses a roughly two-second window to distinguish stable low/high from repeated blinking. Reports are sent while docked, so offline/undocked views show the last reported state. The firmware requests 80 MHz undocked and 160 MHz docked. After successful queue drain and settings/status exchange it turns off Wi-Fi for five minutes, or wakes earlier on a detected CHG change. Live charge reporting and current savings need bench measurements.

Certificate-chain and IP SAN verification with the exact pin is the default. The Phase 1c bench override -TlsPinOnly validates the exact peer SHA-256 pin before sending any control or audio bytes, while skipping CA/SAN validation and expiry enforcement on that path. The staged LAN certificate is valid until November 24, 2027 at 7:30:10 PM ET. Plan rotation at least 30 days early. Drain queued segments with the old certificate, stage a new cert for the reserved LAN IP, flash the new pin and switch the intake certificate during the same bench window, then verify a signed synthetic upload. The firmware has a single configured pin.

`Prepare-Config.ps1` always stages `Phase1b/Wearable`. Leaving `-EnableMicrophone` off keeps capture synthetic. The old `-Phase1b` switch remains accepted for existing commands.

For Phase 1b only, the planned battery divider is BAT → 10 kΩ → D4/GPIO5 → 10 kΩ → GND. Share ground. Verify the midpoint with a meter before connection. The firmware averages eight ADC readings once per dock status session. It reports ADC mV and a 2× battery estimate for bench calibration. The percentage uses an approximate 1S LiPo voltage curve and can shift under load or charge. ADC sampling is on demand. The two fixed resistors still draw roughly 0.21 mA at 4.2 V. This variant uses D4 and leaves D5 available.

On dock the device syncs its clock, posts a signed report, uploads its queue, then fetches, saves and reports the latest settings revision. Voice sensitivity is persisted for future use. The device reports charging as unknown because PGOOD indicates input power. Verify raw and scaled ADC voltage, persistent settings after reboot, variable segment length, LED brightness and dock transitions on hardware.

The default sketch writes synthetic 16 kHz, signed 16-bit little-endian mono PCM. It cuts a full segment at 4,800,000 samples. Docking finalizes a nonempty short segment, then enables Wi-Fi and drains the microSD queue. Undocking disables Wi-Fi and begins a new recording if recording is enabled and the SD card has space. The bundled configuration contains no credentials and leaves microphone capture disabled.

## Build and configure on this PC

Arduino CLI 1.6.0, Espressif Arduino core 4.0.0, and ArduinoJson 7.4.3 are installed in work/arduino. Run the examples from the project root, which contains outputs and work.

~~~powershell
$cli = '.\work\arduino\arduino-cli.exe'
$cliConfig = '.\work\arduino\arduino-cli.yaml'
$board = 'esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default'
& $cli --config-file $cliConfig compile --fqbn $board .\outputs\firmware\Phase1b\Wearable
~~~

For the first bench test, use the prepared TLS certificate and HMAC setup to send **synthetic** audio with the microphone disabled. Prepare-Config prompts for the Wi-Fi password locally and writes the configured sketch under work/wearable-private. Anthony will reserve 192.168.50.215 for the PC's Ethernet adapter on the router before the first flash. The staged certificate SAN and firmware pin are tied to that address and certificate. A change of address requires a matching certificate and a firmware rebuild with its new pin.

~~~powershell
$sketch = & .\outputs\firmware\Prepare-Config.ps1 -WifiSsid 'YOUR_2_4_GHZ_WIFI_NAME'
& $cli --config-file $cliConfig compile --fqbn $board --output-dir .\work\wearable-private\flash $sketch
& $cli --config-file $cliConfig board list
& $cli --config-file $cliConfig upload --fqbn $board --port COM_NUMBER --input-dir .\work\wearable-private\flash $sketch
~~~

Replace COM_NUMBER with the detected COM port. Keep configured source and compiled firmware files private because they embed the Wi-Fi password and device HMAC key. Windows ACLs on the staged server private key and device key map limit access to the current account, Administrators and SYSTEM. For an isolated synthetic HTTP bench, Prepare-Config also accepts -SyntheticHttp. Use -EnableMicrophone after the secure synthetic tests below pass.

Start secure intake in a separate PowerShell terminal.

~~~powershell
& .\work\.venv\Scripts\python.exe .\outputs\intake.py --host 192.168.50.215 --data-dir .\work\wearable-data --tls-cert .\work\wearable-private\server-cert.pem --tls-key .\work\wearable-private\server-key.pem --hmac --hmac-keys .\work\wearable-private\hmac-keys.json
~~~

To verify the stitched WAV during the bench test, run the worker in another terminal.

~~~powershell
& .\work\.venv\Scripts\python.exe .\outputs\worker.py --data-dir .\work\wearable-data
~~~

A newly booted device may have no wall-clock time. While docked, it opens a separate TLS connection and uses the exact certificate fingerprint as the trust check before requesting GET /v1/time. This connection carries only the time request and response. The device then uses the PC time on a new connection with regular certificate verification and the same pin before any upload. This requires only the PC. Until the first successful sync in a boot, the device records a null timestamp with uncertain confidence. It refreshes the clock on each docking.

## Dock input, controls, and storage

- D0/GPIO1 reads the Adafruit bq24074 PGOOD output with an internal pull-up and the planned external 10 kΩ pull-up to 3V3. LOW means valid input power. Use shared ground. For the USB-powered bench with PGOOD disconnected, leave D0 open for undocked and tie it to GND to dock. The firmware requires 300 ms of stable dock assertion. If bench measurements call for inverted logic, use -DockActiveHigh when provisioning and match the external bias to that circuit. The charger's board schematic shows its PGOOD indicator LED path from OUT. Measure PGOOD against the XIAO ground in powered and unpowered combinations before connecting it directly. Keep GPIO1 within the XIAO's 3.3 V logic limits. [Adafruit pinout](https://learn.adafruit.com/adafruit-bq24074-universal-usb-dc-solar-charger-breakout/pinouts) · [Adafruit schematic](https://github.com/adafruit/Adafruit-BQ24074-PCB)
- D1/GPIO2 takes a normally open button to GND. While undocked, a short press adds a bookmark on release if recording. Hold about two seconds to stop or restart recording. Restart begins a new recording ID. A manual pause survives docking and undocking during the same boot. Reboot returns to recording enabled.
- Wire the external LED from D3/GPIO4 through 1 kΩ to GND with the anode toward GPIO4. Slow blink means recording, solid means docked or uploading, fast blink means a storage or upload fault, and off means idle. Two quick flashes confirm a successful long-press action. GPIO21 serves as SD chip select and is never used for status. D2/GPIO3, GPIO0, and the camera controls are avoided. D4/D5 are reserved for the future divider. D8–D10 remain the SD SPI bus. The PDM microphone uses GPIO42/41. [Seeed board pin assignments](https://wiki.seeedstudio.com/xiao_esp32s3_pin_multiplexing/)
- Use a FAT32 microSD. Files live under /wearable. The SD journal preserves segment identity and the PCM is flushed roughly once per second. On reboot the sketch finalizes recoverable whole samples under the original ID and sequence. Newly captured audio uses a new recording ID. Completed sidecars stay immutable across retries. An interruption can lose samples still buffered by the device or card.
- If free space falls below 64 KiB, capture stops and the firmware attempts to finalize the current segment. Queued files are preserved. Successful docked uploads can free space, after which recording can resume when undocked if the button has left it enabled. An actual write failure stops capture, retains the journal and bytes for recovery, and requires a restart. Cleanup deletes only segments already acknowledged by the PC.
- Physical release must persist for 75 ms by default. Set `DOCK_RELEASE_DEBOUNCE_MS` to 50–100 ms in the private header. A confirmed release latches even if PGOOD reasserts during a socket call. Serial bench `u` releases immediately when D0 is open. SD cleanup requires a matching validated receipt. If intake committed before the connection dropped, replay returns the original receipt.
- The 25-second loop-task watchdog is fed while uploading and hashing recovered files. Boot logs and persists the named ESP-IDF reset reason. Signed status reports `reset_reason` and the NVS-backed boot counter as `reset_count`. The counter includes routine and watchdog boots.
- Three terminal responses for the same segment from the pinned endpoint quarantine it under `/sd/wearable/rejected/`. The SD journal counts at most one response per segment per 60 seconds using the synchronized clock, even across reboot. Quarantine preserves PCM, sidecar, and the rejection history. Pending moves recover at boot. Transport, authentication, settings, and throttling errors leave the segment in the queue.
- To requeue a quarantined segment, power off the board and remove the SD card. Keep a local backup of the archived triplet. Resolve the rejection, then move the `.reason` file to a separate history folder on the card. Move the matching `.pcm` and `.json` back to `/wearable/`, keeping the original filenames and moving the JSON last. If repair changes PCM bytes, the sidecar checksum and any affected metadata must match before replay.

## Docked power and telemetry

Normal-mode TX defaults to `wifiTxPowerQuarterDbm=44` (11 dBm). Saved device settings can override it. USB bench uses `BENCH_WIFI_TX_QUARTER_DBM=68` (17 dBm) and takes precedence over those settings. Provision with `-WifiTxPowerQuarterDbm` or `-BenchWifiTxPowerQuarterDbm`. Status reports the driver-reported effective cap and its source. Serial records the attempted bytes, elapsed time, and KiB/s. Check peak battery current separately from throughput. [TI charger datasheet](https://www.ti.com/lit/ds/symlink/bq24074.pdf) · [Espressif Wi-Fi power API](https://github.com/espressif/arduino-esp32/blob/master/libraries/WiFi/src/WiFiGeneric.h)

## Acceptance on arrival

1. Leave microphone mode disabled for the first flash. Confirm USB serial at 115200 and the SD boot status. Leave D0 open for a short recording, tie it to GND, and confirm an acknowledged short segment and a playable stitched WAV on the PC. Repeat after a full five-minute boundary. Verify short-press bookmarks, long-press stop/start, and the LED indications.
2. Stop intake while the board is docked, then restart it and confirm the pending upload succeeds. Disconnect D0 from GND mid-upload and confirm the SD pair survives until a later validated receipt. Reset the board while capturing and verify that recovered bytes retain their old identity. Use a nearly full test card to verify capture stops, an eligible queued segment can upload, and no queued segment is overwritten.
3. From a physical device on the same Wi-Fi, check reachability to the PC on TCP 8765. If the peer is blocked, check that the interface is Private and use an elevated, local-subnet-only inbound rule for this port if needed. The PC's WSL virtual interface has already exercised this path. Physical Wi-Fi reachability remains pending.
4. Run synthetic HTTPS with a deliberately incorrect pin, then with an incorrect HMAC key. In both cases the SD files should remain. Restore the verified configuration. Finally enable microphone capture and verify the sound, sample format, bookmark timing, SD write behavior and charger signal.

The PC service and worker instructions, metadata fields and exact receipt format are in the [intake README](../README.md).

