# Phase 1 synthetic test report

Run on November 24, 2026, on the Windows PC using CPython 3.11.15. The test harness ran against real intake and worker subprocesses with disposable service-owned SQLite files. The full run exited successfully.

| Check | Observed result |
| --- | --- |
| Full and partial uploads | A full 9,600,000-byte segment and a shorter final segment were accepted. The final segment arrived first with a new boot ID, a reset monotonic offset, and a null uncertain timestamp. |
| Invalid uploads | A missing multipart close, a bad checksum, short complete PCM, odd-byte truncated PCM, an unsupported sample rate, and an out-of-range bookmark were rejected. |
| Identity and deduplication | Four concurrent uploads of one segment returned the same receipt. Reformatting the sidecar JSON retained the receipt and original stored sidecar. The same recording ID on a second device was independently stored. Changed metadata and uploads past a truncated final sequence returned 409. |
| Storage and restart | The worker was stopped while the service committed a backlog. Forcibly stopping and restarting intake preserved the receipt, original sidecar, and single stored file pair per segment. An injected failure writing the sidecar returned 503, left no index row, and recovered on retry. |
| Out-of-order processing | A recording with sequence zero missing stayed queued. After the gap was filled, the worker processed it. The separately tested two-segment WAV matched the original PCM concatenated in sequence order byte-for-byte. |
| Offline retry | The client saw a connection failure, retained both pending files, then replayed after intake returned. The files were removed by the harness after it checked the receipt. |
| HMAC and pinned TLS | A valid signed upload over HTTPS succeeded. Missing, incorrect and unknown-device signatures were rejected. Sidecar tampering failed signature validation, a payload substitution failed the PCM checksum, and a wrong certificate pin failed before upload. |
| Local CPU transcription | faster-whisper 1.2.1 with a local tiny.en model upgraded stub results. Windows text-to-speech input produced “This is a synthetic recording. The lighthouse test passed.” |
| LAN bind | The upload-only suite also passed when the PC used its Ethernet IPv4 address instead of loopback. The client ran on the same PC. |

The run used synthetic PCM and synthetic speech. A second physical LAN device, firmware running on the ESP32, charger-triggered upload, and physical power-loss recovery remain untested. The worker was tested stopped and running locally. LM Studio and Hermes were outside the execution path, and no actual GPU saturation test was run. No Hermes records were modified. The original HTTPS certificate and key were temporary loopback fixtures.

## Firmware preparation follow-up

The default synthetic firmware and a configured microphone/TLS firmware both compiled and linked for the XIAO ESP32-S3 with hardware USB CDC enabled. The board target was esp32:esp32:XIAO_ESP32S3 with Espressif Arduino core 4.0.0 and ArduinoJson 7.4.3. The synthetic build used 983,928 bytes of flash and 46,752 bytes of static RAM. The configured build used 1,146,636 bytes of flash and 48,224 bytes of static RAM.

An Ubuntu WSL client used its virtual Ethernet network to reach the Windows intake bound to 192.168.50.215:8765. It verified the staged certificate's exact SHA-256 pin before fetching the clock, then opened a new connection with certificate verification, checked the pin again, and sent a signed synthetic segment. The PC returned a matching durable receipt. The Windows regression suite also verified the time response over pinned HTTPS and retained the existing negative signature and pin tests.

The firmware setup script generated a secure test sketch and an HTTP synthetic test sketch with placeholder network settings. It refused to configure microphone capture over HTTP. The locally staged TLS private key and device HMAC key are restricted to the current Windows account, Administrators and SYSTEM. The test listeners were stopped afterward. Windows Firewall was left as configured.

Physical Wi-Fi, the dock's electrical signal, real microphone output, and microSD recovery on the board remain hardware acceptance tests. Neither real Wi-Fi credentials nor real audio were used.

## Pre-flash review changes

The fake-device harness passed two deliberate disconnects. A mid-body disconnect left no committed index row. In a second case the PC committed a full upload before the fake device closed its connection without reading the receipt. Both cases retained the local pair until a retry returned a validated receipt. The post-commit retry kept a single indexed segment. The full regression suite also passed with pinned HTTPS, HMAC and local CPU faster-whisper.

The review build defaults to active-low PGOOD and an 11 dBm Wi-Fi TX cap. Provisioning also successfully generated active-high logic and an 8.5 dBm cap. GPIO release detection, button gestures, LED behavior, SD-full pause and recovery, and battery current remain physical-board tests.

Both final builds compiled and linked with the XIAO ESP32-S3 hardware USB CDC target and warnings enabled. The secure synthetic build used 1,124,072 bytes of application flash and 48,816 bytes of static RAM. The microphone-enabled secure build used 1,152,536 bytes of application flash and 48,816 bytes of static RAM. The linker figures exclude runtime stack and heap peaks.

## Phase 1b dashboard

The Phase 1b Windows integration test ran the actual TLS intake, loopback dashboard, service-owned SQLite store and separate worker against disposable synthetic data. The original Phase 1 fake-device suite passed again.

| Check | Result |
| --- | --- |
| Device control | Pinned TLS status and settings passed. Missing HMAC, wrong-path HMAC and stale timestamps were rejected. An exact status replay did not advance last seen. The dashboard showed the requested revision pending until the device reported it, and exposed a device-reported TX cap that differed from the baseline. |
| Dynamic capture | A complete 15-second segment was accepted under its settings revision. The wrong length and unknown revision were rejected. An old revision replay stayed valid after publishing a newer one and the daily counter stayed deduplicated. |
| Worker and playback | Pause held queued work, resume let it finish, and faster-whisper produced local artifacts. WAV range requests returned HTTP 206 with the expected RIFF header. Bookmark offsets and recording duration matched the inputs. A re-run produced a new WAV generation. |
| Delete and browser boundary | Mismatched confirmation, a foreign Host and a mutation without same-origin headers were rejected. Confirmed deletion removed raw and derived files on the temporary store, and a device replay was rejected by the tombstone. |
| Migration | A copy of a Phase 1 SQLite database migrated successfully. Backfilled sidecar time matched the existing file and the original metadata digest stayed intact. |
| Hermes and UI | The live Hermes Workbench bundle served the localhost link. The dashboard was verified on IPv4 loopback. Edge rendered the fake-device overview and a settings page showing pending revision 2 and applied 15-second length. The screenshot uses a separate fixture. The live dashboard uses the normal wearable data directory. |

Both Phase 1b variants compiled for the XIAO ESP32-S3 with hardware USB CDC and warnings enabled. Secure synthetic used 1,151,670 bytes of program flash and 49,356 bytes of static RAM. Secure microphone used 1,179,862 bytes of program flash and 49,356 bytes of static RAM. Runtime stack and heap peaks are outside these figures.

On-device ADC calibration, settings persistence under power loss, and radio behavior remain hardware acceptance checks. The current PGOOD input supplies dock-power state. Direct charging state stays unknown until separate sensing is added. The v2 items are design notes only.

## Phase 1c review regression

- The approved Phase 1 first-flash sketch files were compared with the previous handoff ZIP and are byte-identical.
- The Windows Phase 1 regression passed with the new rejection for unsigned mic-prefixed uploads. The expanded integration suite verified signed charge/battery telemetry, matching 410 deletion receipts, search offsets, an editable speaker label and tag, transcript retention after raw audio expiry, guarded approval snapshots, and confirmed privacy windows with late synced uploads. Test data stayed disposable.
- A temporary database initially hit a SQLite WAL initialization race when intake and dashboard started together. Initialization now retries transient lock errors, and the rerun passed.
- In five Windows loopback TLS and HMAC uploads of 9,600,000 PCM bytes, request-through-receipt time was 0.092–0.123 seconds. Median was 87,517 KiB/s (85.5 MiB/s). This is a PC timing baseline. The ESP32, Wi-Fi link, charger and SD path were outside the measurement.
- The Workbench patch uses the native owner dashboard plugin route and read-only approval data. The live static plugin bundle and auth boundary were checked. The new notification route still needs a loaded Workbench router and an authenticated Chief browser session for a full live delivery check.
- Phase 1c firmware 1.2.0 compiled and linked for XIAO ESP32-S3 with PSRAM=opi, hardware USB CDC, and warnings enabled. The secure synthetic build used 1,157,082 bytes of flash. The secure microphone build used 1,172,170 bytes. Both used 62,112 bytes of static RAM. The PDM DMA allocation and TLS runtime stack/heap are outside those static figures.

Physical microphone and SD stall behavior, CHG voltage/fault states, actual TLS heap/stack high-water marks, battery calibration, Wi-Fi duty cycle and real throughput remain bench tests. Retention and privacy delete are local operations. Test-only source audio and transcripts were used.

## Dashboard polish, pass 1 · November 25, 2026

- Loaded a disposable docked fake device through the unchanged fake_device.py client and TLS intake. The fixture captured 15 gapped segments, a 14% battery report, three pending device uploads, 54 min 37 s of audio, 13 bookmarks, five completed transcriptions, and two queued recordings.
- In Edge, verified four views in both explicit themes, retained Light across reload, opened a transcript from its timeline block, and jumped to a bookmark with the modal audio player. The eight captures in Dashboard-Polish-Screenshots are 1251 × 1025 window screenshots. The layout has narrow breakpoints and an ultrawide content cap; those extreme viewport sizes were not separately captured.
- Sent 700 genuine two-minute synthetic segments through the unchanged fake device. The prior-day timeline rendered in Edge and showed 700 segments, 23 h 20 min recorded, and an API total of 700 bookmarks. The day API took 2.124 s on the cold measured request, followed by 50.1, 55.0, 60.0, and 53.5 ms on four warm requests. The browser render was checked visually; those timings are API round trips. The day fetch currently scans the selected device’s index and reads sidecars for capture time and bookmarks.
- The status snapshot accurately reported healthy TLS intake, stopped worker, last seen, and wearable storage for the fixture. A probe against an unused loopback port returned intake down and no device report. Checked text pairs had a minimum contrast of 5.09:1 in Light and 6.52:1 in Dark. Timeline blocks use roving keyboard focus.
- The Phase 1c Windows regression passed, including authenticated status, worker controls, range playback, search, label and tag updates, retention, and confirmed deletion. Source changes are confined to dashboard.py and dashboard-ui. The archive excludes the disposable data, certificates, model files, and private configuration.

The status strip polls every 30 seconds when visible. It updates its own elements and leaves the timeline, playback, selection and forms alone. The server caches the health probe for 15 seconds and disk usage for 60 seconds. If intake is on the LAN TLS listener, launch the dashboard with --intake-url set to that listener’s /healthz URL and --intake-ca set to its public certificate.


## Dashboard Polish Pass 1.1

Windows measurements used the accepted Pass 1 bundle and Pass 1.1 on the same
disposable fake-device metadata and synthetic transcript fixture. The selected
day contained 700 two-minute captures in both runs. The 15,000-segment run added
14,300 older captures. Each capture was a separate recording, so overview
pagination and transcript reads were exercised even without session merging.
Durable PCM uploads were exercised separately. Timings are end-to-end localhost
HTTP in milliseconds. First is the first request to that route. Warm is the
median of its next three requests. OS disk caches were left in normal operation.
The first Pass 1.1 day request includes populating an empty projection.

| Total segments | API | Pass 1 first / warm | Pass 1.1 first / warm | Response bytes before → after |
| ---: | --- | ---: | ---: | ---: |
| 700 | /api/day | 3,581.8 / 51.6 | 4,580.3 / 91.5 | 110,055 → 111,560 |
| 700 | /api/overview | 578.1 / 157.6 | 19.4 / 15.9 | 197,249 → 28,630 |
| 15,000 | /api/day | 79,582.7 / 2,544.1 | 2,493.3 / 95.3 | 110,055 → 111,560 |
| 15,000 | /api/overview | 13,374.2 / 5,159.6 | 44.3 / 22.6 | 4,215,549 → 33,910 |

The day endpoint now includes the daily transcript summary. That adds work to
the 700-recording warm case. Windows first-access latency was variable. The
earlier 700-row backfill with recently seeded sidecars took 219 ms, and the
repeat with a fresh fixture copy took 4.58 s. Once indexed, the day query reads the selected
range and transcripts for its recordings. Backfill and new uploads still incur
a one-time cost for each new sidecar. Overview returns 50 recordings per page.
Disk usage is a measured directory total cached for 15 minutes.

- Phase 1b integration suite passed against disposable services, including
  pinned TLS/HMAC, durable uploads, dashboard guards, settings revisions,
  worker controls, deletion receipts and WAV range playback.
- Windows worker lock probe verified the status read can detect the worker's
  byte-range lock without taking it. Byte comparison of Phase 1c, Pass 1 and
  Pass 1.1 confirmed 14 protected files match across all three.
- The Hermes patch tool passed no-write dry run, missing-anchor refusal before
  writes, three-file backup and apply, changed-file refusal, and byte-exact
  revert on a disposable Workbench fixture. A Hermes rebuild replaces the
  compiled files under `dist`. The prior Phase 1c patch is present in Anthony's
  install, and the inspected install has no pre-patch backup. The Pass 1.1 tool
  was exercised on disposable files only.

### Reproduce a synthetic day

Point both disposable services at one test data directory. The HTTPS test
intake needs HMAC enabled with the fixture device in the JSON key map.
Supply its public PEM and DER SHA-256 pin.

```powershell
python fake_device.py --full-day xiao-load --segments 700 --day 2026-11-23 --url https://127.0.0.1:18765 --dashboard-url http://127.0.0.1:18766 --key-file test-keys.json --certificate test-cert.pem --pin-sha256 <DER_SHA256>
```

Each segment is two minutes. The fixture groups consecutive segments into
recordings, inserts gaps, adds bookmarks, drops the simulated battery voltage,
and reports the queue draining to zero while charging. It sets a 120-second
recording revision for the fixture device through the normal dashboard API.

### Pass 1.1 fixture and browser checks

- The full-day flag completed a 700-segment pinned-TLS/HMAC run on Windows.
  The selected fixture day held 23 h 20 min across 20 recordings and 234
  bookmarks, with validated 120-second seek offsets. The final report showed
  8% battery, docked and charging, and an empty device queue.
- With Home open in Edge, a separate 45-second marked upload changed Today
  from 54 min 37 s and 13 bookmarks to 55 min 22 s and 14 bookmarks. The
  timeline went from 15 to 16 segments and the strip changed to Synced on
  the scheduled poll. The page stayed open throughout.
- Edge showed `0 on device` and `1,412 uploaded today` as spaced, localized
  numbers. The full-day timeline showed the 700 captures as 20 adjacent
  recording blocks. Selected-day summary isolation and the device's
  24-hour battery window were also verified through the API. A targeted JS
  regression check verified a bookmark just before a passage boundary highlights
  the expected passage and seeks to the precise bookmark time.
- Home screenshots were captured in Edge. The narrow and ultrawide viewport
  settings were 400 × 1440 and 3440 × 1440 CSS pixels, respectively, with
  2× pixel ratio in the PNG exports. Hardware and the physical ultrawide
  display were outside this synthetic test.

## Local speaker labeling · December 1, 2026

- Two synthetic enrollment clips yielded 83.2 seconds of detected speech and 0.945 across-clip cosine consistency. The test voiceprint stayed in the private work directory.
- On a held-out, two-voice synthetic fixture, the 0.55 threshold gave 98.0% time-weighted attribution accuracy and 98.0% coverage over 45.3 seconds of reference speech. The remaining labeled time was Unknown. There were zero cross-label errors in this fixture.
- Quantized segmentation, clustering, and per-turn scoring took 2.60 seconds on a roughly one-minute file, or 2.49 seconds per audio minute, using two CPU threads on the i7-12700K. The timing excludes model loading and faster-whisper. The RTX 3080 Ti was idle for this path.
- Verified intake-to-worker processing in a disposable store, labeled words, scores and Moments in the saved artifact, playable WAV retrieval, and both **Moments I said** filters with seek in Edge. The live dashboard accepted the new query option with the existing worker active.
- Real Anthony enrollment, mixed-speaker XIAO accuracy, and pyannote.audio CUDA latency have not been measured.
