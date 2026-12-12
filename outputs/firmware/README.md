# XIAO ESP32-S3 Sense firmware

The supported sketch is [Phase1b/Wearable](Phase1b/Wearable/). For a USB-only first flash, use synthetic capture and pass `-BenchUsbPower` when staging. The [archived sketch](archive/DO-NOT-FLASH.md) predates the certificate-digest fix.

## Production 1.4.1

Production starts continuous microphone capture after a stable undock, with Wi-Fi off. The ESP-IDF PDM RX driver reads GPIO42 (clock) and GPIO41 (data) into 16 kHz signed 16-bit little-endian mono PCM. It uses the same input as the timed USB mic test and applies no software gain. Dock assertion finishes the current nonempty chunk, stops capture, then starts the signed, pinned HTTPS upload. Release cancels an in-flight transfer and leaves any unacknowledged files queued. Physical dock IDs and timestamps keep their existing persistence and retry rules.

The unconfigured production default is 60 seconds per chunk, about 498 kB in IMA ADPCM or 1.92 MB in PCM. Provision with `-PcmCodec` for PCM. See the [1.4.1 bench acceptance](BENCH-1.4.md). A previously persisted settings revision keeps its selected length of 15–300 seconds. The dashboard requires an explicit length when creating the first saved revision. A 1.2.x board still uses 300 seconds at revision zero and adopts a chosen length only after it applies a saved revision. Production starts a new recording ID at a chunk boundary at least every ten minutes, with the microphone kept running. A dock session can contain many such groups. PCM uses 115.2 MB per hour. Eight hours use about 0.92 GB. A nominal 32 GB card holds about 278 hours before FAT32 overhead, reserve and queued data. This is a storage estimate. Measure battery runtime and SD write latency separately. The boot log reports free heap, PSRAM and SD capacity.

Deploy the compatible intake before flashing 1.4.1. Before a wear test, dock once to synchronize the board clock, then leave the board powered when undocking. Automatic review uses consecutive confirmed dock boundaries and excludes uncertain capture times. A manual date range can use upload times for uncertain recordings during bench testing.

### Review wiring and bench notes

| Function | Pin | Bench configuration |
| --- | --- | --- |
| PGOOD | D0/GPIO1 | Active low, internal pull-up and planned 3.3 V pull-up. Measure the charger LED-path voltage first. |
| Bookmark and capture toggle | D1/GPIO2 | Active-low button to ground. |
| Status LED | D3/GPIO4 | External active-high LED with series resistor. |
| Battery divider | D4/GPIO5 | Two 100 kΩ resistors. Top at charger BAT, midpoint to D4, bottom to shared GND. Add 100 nF from midpoint to GND. |
| CHG | D5/GPIO6 | Active low, internal pull-up. Verify the LED path and GPIO voltage before connecting. Set chgPin to -1 to disable. |

Firmware 1.5.0 uses 34 × 1020-frame internal PDM DMA buffers (about 2.17 seconds), up to 8 KiB SD writes, a five-second flush cadence and a 256 KiB free-space reserve. Select PSRAM=opi for this review build. Its DMA buffers remain driver-managed. Serial reports per-segment observed overflow samples, maximum write and sync latency, loop-task stack watermark and minimum free heap after uploads or status. The boot banner reports the effective chunk length, revision, source and nominal DMA milliseconds. The first enabled PDM start reports free internal DMA-capable heap and largest contiguous block. Measure those values, actual SD stalls and dropped samples on Board A.

When provisioned with `-BatterySense`, GPIO5/ADC1 measures BAT through two 100 kΩ resistors with shared ground and a 100 nF capacitor from the ADC midpoint to ground. At 4.2 V the midpoint is approximately 2.1 V and the divider draws roughly 21 µA. The circuit has no Schottky diode. In 1.5.0, battery telemetry takes a 16-read calibrated burst roughly once a minute and rejects values outside 3.00–4.35 V or a burst spread greater than 180 mV at BAT. The five-second low-battery guard remains separate. Activity is the firmware phase at the instant of sampling. An SD-write sample is taken at the flush boundary, and the firmware does not sample in the middle of a blocking write or HTTPS transfer. Verify the midpoint with a meter and calibrate the scaled value under load before enabling the guard. Three plausible samples at or below 3.40 V, sampled five seconds apart, finalize capture and latch a low-battery stop. Capture can resume after a dock and a credible undocked reading of at least 3.60 V. Battery sensing is disabled by default pending the divider and calibration. Cell protection is a separate hardware requirement.

Certificate-chain and IP SAN verification with the exact pin is the default. The bench override `-TlsPinOnly` validates the exact peer SHA-256 pin before sending any control or audio bytes. The staged LAN certificate is valid until November 24, 2027 at 7:30:10 PM ET. Plan rotation at least 30 days early. Drain queued segments with the old certificate, stage a new cert for the reserved LAN IP, flash the new pin and switch the intake certificate during the same bench window, then verify a signed synthetic upload.

`Prepare-Config.ps1` stages `Phase1b/Wearable`. The default provisions continuous production microphone capture. For a USB-only synthetic bench test use `-BenchUsbPower` with the paired MAC-derived `-DeviceId`. For the timed secure mic test add `-BenchUsbMicrophone` and send `r` for a 30-second take. Both USB bench builds accept `d` and `u`. Production ignores those commands. `-SyntheticHttp` is an explicit compile-time fixture for isolated HTTP tests.

On dock the device syncs its clock and reports at drain start, after 60 seconds or 25 processed chunks, and at drain end. It uploads the next chunk as soon as the previous one succeeds. A failure waits three seconds initially, increasing to at most 60 seconds if failures continue. Each chunk uses its own signed and pinned connection. At drain end the board fetches, saves and reports the latest settings revision. Wi-Fi stays off undocked, so the dashboard displays the last dock snapshot. `recorded_while_undocked` reports whether that wear period wrote PCM. `uploading` indicates the dock queue is pending or draining. `storage_full` includes a space stop during the wear period, even if uploads subsequently free space. `low_battery` is available with a valid battery measurement or a latched low-battery stop.


Telemetry appends to /wearable-battery.log on the card. Docking rotates the active file to /wearable-battery.pending and sends up to 12 samples per signed status when the pinned intake advertises battery_status: 1. The PC deduplicates by device, boot, and uptime. A reset can replay acknowledged samples. The pending file is removed after acknowledgement of the final batch. A truncated tail is ignored. If the card is unavailable, its capture reserve is exhausted, or the active battery log reaches 2 MiB, history can have gaps. Audio has priority. No additional radio wakeups are scheduled. Battery samples on a boot that never obtained a trusted wall clock are stored without a daily chart position.

Deploy the PC from merged main first and verify that its pinned /v1/time advertises battery_status: 1. Re-provision using the existing Board A settings and -BatterySense only if the documented divider is already connected and calibrated. Use the production sketch and the board configuration below. Select the detected COM port and leave Erase All Flash Before Sketch Upload disabled. Confirm the 1.5.0 boot banner, compare ADC readings with a meter, and verify battery samples after the first dock.

## Build and configure on this PC

Arduino CLI 1.6.0, Espressif Arduino core 4.0.0, and ArduinoJson 7.4.3 are installed in work/arduino. Run the examples from the project root, which contains outputs and work.

~~~powershell
$cli = '.\work\arduino\arduino-cli.exe'
$cliConfig = '.\work\arduino\arduino-cli.yaml'
$board = 'esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default,PSRAM=opi'
& $cli --config-file $cliConfig compile --fqbn $board .\outputs\firmware\Phase1b\Wearable
~~~

For the first bench test, use the prepared TLS certificate and HMAC setup to send **synthetic** audio with the microphone disabled. Prepare-Config prompts for the Wi-Fi password locally and writes the configured sketch under work/wearable-private. Anthony will reserve 192.168.50.215 for the PC's Ethernet adapter on the router before the first flash. The staged certificate SAN and firmware pin are tied to that address and certificate. A change of address requires a matching certificate and a firmware rebuild with its new pin.

~~~powershell
$sketch = & .\outputs\firmware\Prepare-Config.ps1 -WifiSsid 'YOUR_2_4_GHZ_WIFI_NAME' -BenchUsbPower -DeviceId 'YOUR_PAIRED_DEVICE_ID'
& $cli --config-file $cliConfig compile --fqbn $board --output-dir .\work\wearable-private\flash $sketch
& $cli --config-file $cliConfig board list
& $cli --config-file $cliConfig upload --fqbn $board --port COM_NUMBER --input-dir .\work\wearable-private\flash $sketch
~~~

Replace COM_NUMBER with the detected COM port. Keep configured source and compiled firmware files private because they embed the Wi-Fi password and device HMAC key. Windows ACLs on the staged server private key and device key map limit access to the current account, Administrators and SYSTEM. For an isolated synthetic HTTP bench, Prepare-Config also accepts -SyntheticHttp. For production, use the paired DeviceId and omit the bench switches after the secure synthetic tests below pass.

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

- D0/GPIO1 reads the Adafruit bq24074 PGOOD output with an internal pull-up and the planned external 10 kΩ pull-up to 3V3. LOW means valid input power. Use shared ground. For the USB-powered bench with PGOOD disconnected, leave D0 open for undocked and tie it to GND to dock. The firmware requires two seconds of stable dock assertion by default. For a verified regulated 5 V VBUS signal instead, provision with `-DockActiveHigh`. A 10 kΩ upper and 15 kΩ lower divider with shared ground gives about 3.0 V at 5.0 V and 3.15 V at 5.25 V. Verify the maximum voltage, GPIO bias and unpowered behavior before connecting. The high-active input uses the external divider for its pull-down. The charger's board schematic shows its PGOOD indicator LED path from OUT. Measure PGOOD against the XIAO ground in powered and unpowered combinations before connecting it directly. Keep GPIO1 within the XIAO's 3.3 V logic limits. [Adafruit pinout](https://learn.adafruit.com/adafruit-bq24074-universal-usb-dc-solar-charger-breakout/pinouts) · [Adafruit schematic](https://github.com/adafruit/Adafruit-BQ24074-PCB)
- D1/GPIO2 takes a normally open button to GND. While undocked, a short press adds a bookmark on release if recording. Hold about two seconds to stop or restart recording. Restart begins a new recording ID. A manual pause survives docking and undocking during the same boot. Reboot returns to recording enabled.
- Wire the external LED from D3/GPIO4 through 1 kΩ to GND with the anode toward GPIO4. Slow blink means recording, solid means docked or uploading, fast blink means a storage, battery or upload fault, and off means idle. Two quick flashes confirm a successful long-press action. GPIO21 serves as SD chip select and is never used for status. D2/GPIO3, GPIO0, and the camera controls are avoided. D4 is reserved for the optional BAT divider and D5 for a qualified CHG signal. D8–D10 remain the SD SPI bus. The PDM microphone uses GPIO42/41. [Seeed board pin assignments](https://wiki.seeedstudio.com/xiao_esp32s3_pin_multiplexing/)
- Use a FAT32 microSD. Files live in /wearable on the card. Each chunk has a durable .open journal before PCM begins, five-second PCM flushes, and a finalized .json after PCM sync and checksum. A normal power loss can lose the buffered tail of the in-progress chunk. At boot the firmware logs recovery of a complete or partial chunk under its original ID and sequence, or discards an empty journal. An unreadable nonempty chunk or an orphan PCM file stays on the card for recovery. Boot cleans stale recorder .tmp files and status reports the count of failed journals and orphan PCM it found. FAT32 or card corruption can affect previously finalized files.
- Before opening a chunk, the firmware requires space for the full chunk plus 256 KiB. If it reaches that reserve mid-chunk, it stops and attempts to finalize. A write failure preserves the journal and bytes for restart recovery. A dock drain can free space for the next undock. Only segments acknowledged by the PC are deleted.
- Physical release must persist for two seconds by default. Set `DOCK_RELEASE_DEBOUNCE_MS` to 50–5000 ms in the private header. A confirmed release latches even if PGOOD reasserts during a socket call. Serial bench `u` releases immediately when D0 is open. SD cleanup requires a matching validated receipt. If intake committed before the connection dropped, replay returns the original receipt.
- The 25-second loop-task watchdog is fed while uploading and hashing recovered files. Boot logs and persists the named ESP-IDF reset reason. Signed status reports `reset_reason` and the NVS-backed boot counter as `reset_count`. The counter includes routine and watchdog boots.
- Three terminal responses for the same segment from the pinned endpoint quarantine it under `/sd/wearable/rejected/`. The SD journal counts at most one response per segment per 60 seconds using the synchronized clock, even across reboot. Quarantine preserves PCM, sidecar, and the rejection history. Pending moves recover at boot. Transport, authentication, settings, and throttling errors leave the segment in the queue.
- To requeue a quarantined segment, power off the board and remove the SD card. Keep a local backup of the archived triplet. Resolve the rejection, then move the `.reason` file to a separate history folder on the card. Move the matching `.pcm` and `.json` back to `/wearable/`, keeping the original filenames and moving the JSON last. If repair changes PCM bytes, the sidecar checksum and any affected metadata must match before replay.

## Docked power and telemetry

Production TX defaults to `wifiTxPowerQuarterDbm=78` (19.5 dBm). Saved device settings can override it. USB bench uses `BENCH_WIFI_TX_QUARTER_DBM=68` (17 dBm) and takes precedence over those settings. Provision with `-WifiTxPowerQuarterDbm` or `-BenchWifiTxPowerQuarterDbm`. Status reports the driver-reported effective cap and its source. Serial records the attempted bytes, elapsed time and KiB/s. For the synthetic USB bench, serial also reports microseconds spent scanning the queue, opening the TCP+TLS connection, and sending through the signed receipt. Capture these lines for each synthetic chunk to size connection reuse. Check peak battery current separately from throughput. [TI charger datasheet](https://www.ti.com/lit/ds/symlink/bq24074.pdf) · [Espressif Wi-Fi power API](https://github.com/espressif/arduino-esp32/blob/master/libraries/WiFi/src/WiFiGeneric.h)

## Acceptance on arrival

1. Leave microphone mode disabled for the first flash. Confirm USB serial at 115200 and the SD boot status. Leave D0 open for a short recording, tie it to GND, and confirm an acknowledged short segment and a playable stitched WAV on the PC. Repeat after a full five-minute boundary. Verify short-press bookmarks, long-press stop/start, and the LED indications.
2. Stop intake while the board is docked, then restart it and confirm the pending upload succeeds. Disconnect D0 from GND mid-upload and confirm the SD pair survives until a later validated receipt. Reset the board while capturing and verify that recovered bytes retain their old identity. Use a nearly full test card to verify capture stops, an eligible queued segment can upload, and no queued segment is overwritten.
3. From a physical device on the same Wi-Fi, check reachability to the PC on TCP 8765. If the peer is blocked, check that the interface is Private and use an elevated, local-subnet-only inbound rule for this port if needed. The PC's WSL virtual interface has already exercised this path. Physical Wi-Fi reachability remains pending.
4. Run synthetic HTTPS with a deliberately incorrect pin, then with an incorrect HMAC key. In both cases the SD files should remain. Restore the verified configuration. Then verify production separately with the procedure below.

### Production bench acceptance (owner)

1. After the compatible intake is deployed, stage secure production for the paired device, select XIAO_ESP32S3 with OPI PSRAM, verify and upload. At 115200 baud look for “Ready. Continuous microphone mode.” and firmware 1.4.1 with the resource counts. Use the USB bench variant for serial dock testing.
2. With the qualified dock input installed, dock to sync time, then undock and record past two 60-second boundaries on a fresh settings revision or explicitly select 60 seconds. Speak across a boundary and check the stitched WAV for gaps and the serial overflow counters. Dock mid-chunk and verify the short final chunk, acknowledged queue drain and stable dock ID. Undock during a transfer, confirm queued files survive, and verify a new boundary on the next dock.
3. On a test card, interrupt power during a chunk and verify the recovered or discarded journal message and older finalized chunks. Repeat with restricted free space and confirm prior audio remains. Test low-battery stopping only after installing and calibrating the BAT divider. Follow with a battery-powered long wear test to measure continuity, current and drain time.

### Automated checks

Run `python -B outputs/production_capture_smoke.py` from the project root. This test uses synthetic PCM and a disposable local data directory. Compile and run `outputs/firmware/tests/capture_policy_test.cpp` with a C++17 host compiler to exercise dock debounce, admission to capture, storage reserve checks, partial recovery sizing and the battery guard.

The PC service and worker instructions, metadata fields and exact receipt format are in the [intake README](../README.md).

