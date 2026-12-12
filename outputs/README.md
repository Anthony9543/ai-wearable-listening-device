# Wearable PC intake · Phase 1

The Windows PC accepts synthetic segments over HTTP and stores them in a local directory owned by this service. An HTTP 200 receipt means the service verified the segment, flushed both files, and committed its SQLite index. The worker runs in a separate process and can be stopped while gaming. The intake process has no dependency on LM Studio, Hermes, CUDA, or a model.

The [XIAO firmware handoff](firmware/README.md) covers build, secure configuration, and the hardware arrival tests.

## Firmware 1.4.0 capture and dock drain

Deploy the compatible PC services before flashing 1.4.0. Test database migration on a copy and take verified SQLite backups before deploying. [Owner bench acceptance and targets](firmware/BENCH-1.4.md)

The signed metadata can specify a codec, a speech score from 0 to 100, and the recording's final sequence. Legacy uploads may omit these properties. A new recording is ready for review only after every sequence through the signed final sequence is present. The device persists this sequence on SD before the first upload for that recording. Speech scores prioritize the drain queue without excluding any audio. The PCM fallback uses signed 16 kHz mono samples.

IMA ADPCM sends independent blocks of up to 320 decoded samples. Each starts with a little-endian signed 16-bit predictor, a one-byte index, a reserved zero byte and a little-endian 16-bit sample count. The first PCM sample is the predictor. Nibbles for the remaining samples are packed high first, with a zero padding nibble when needed. The HMAC covers the metadata and its SHA-256 of transmitted bytes. The PC verifies the transmitted digest, decodes, then persists and indexes decoded PCM. Receipts report decoded pcm_bytes and include wire_bytes for ADPCM. The restored PCM covers the entire captured timeline, with the quantization expected from IMA ADPCM. On reboot the device can recover through the last intact block.

The separate below-normal-priority worker runs bundled offline Silero VAD on each ingested chunk, then caches its speech spans and transcription before the drain finishes. The 0–100 voice sensitivity stored with the capture revision maps to threshold 0.75–0.25, with 50 mapping to 0.50. Worker arguments vad-min-span-ms, vad-min-total-ms and vad-padding-ms default to 300, 300 and 250 respectively. The worker merges overlapping padded spans, skips no-speech chunks and transcribes the full chunk on a VAD error. Playback retains the entire file and the transcript shows collapsed no-speech gaps. Re-run speech filter clears the recording's cached decisions and words. The feature does not add new audio pruning.

## Phase 1b dashboard

Firmware 1.5.0 adds minute battery samples via authenticated dock status. Deploy the PC first so pinned /v1/time advertises battery_status: 1. Intake stores samples idempotently in the additive battery_samples table. The Home chart uses the selected local day and records activity alongside voltage. Battery percent is a voltage estimate. Drain and remaining hours are shown only for at least 30 minutes of consecutive, undocked, same-boot readings with a measurable decline. Dock voltage, temperature, and load can shift these estimates. Untimed samples remain stored until a trusted clock mapping for their boot is available.

The top-right Refresh button updates the dashboard and sync status in place. Automatic navigation uses the right-side bubbles on a portrait screen with a wide, asymmetric right inset. Notched landscape phones use the bottom bar. If Safari reports no right inset on the closed Duo, append `?nav=right` before the page fragment (for example `/?nav=right#home`) for a reserved right-side rail. `?nav=bottom` forces the bottom bar. Both overrides work at every width.

### Phase 1c review

The canonical first-flash source is [firmware/Phase1b/Wearable](firmware/Phase1b/Wearable/). On stable dock assertion, the device ends and flushes capture. It resumes after undocking if recording is enabled.

Secure upload deletion replies use HTTP 410 with `status:"deleted"` and the same `device_id`, `recording_id`, `segment_seq` and `sha256`. The device requires authenticated/pinned TLS and a complete match before clearing the local pair through its .acked marker. This also applies when raw audio has expired. Microphone recording IDs prefixed mic- require both HTTPS and HMAC at intake.

Sidecars may add `battery_mv` and `dropped_samples`. The battery value is the most recent undocked BAT estimate. The sample count reflects DMA overrun events observed in the capture session and associated with the segment at finalization. It is omitted if unavailable during power-loss recovery. Status may add `charge_state` (charging, done, fault, not_docked or null), `under_charge`, `undocked_battery_mv`, `undocked_battery_at_ms` and `undocked_battery_boot_ms`. UTC time is null until the device clock is synchronized. The dashboard uses the undocked sample for percentage and exposes dock voltage separately.

The dashboard includes system/light/dark themes, transcript search with timestamp seeking, editable review labels and Car/Class/Music tags, a local daily summary and a battery history. Speaker 1 is the placeholder until diarization/enrollment. Assigning Anthony manually is a label only. The Workbench extension displays local wearable health via its authenticated plugin route and supplies a two-minute in-memory snapshot of pending/held titles while the local Chief or Approvals view is open. The dashboard includes the link into native Approvals. Decisions stay in Hermes. Install or restore the link with link_hermes.py, then apply hermes_review.py. If the running Hermes dashboard has already loaded the plugin router, reload its dashboard process during a maintenance window to pick up the new route.

Privacy windows act on the selected device and delete whole matching recordings. A later segment with a trusted capture timestamp overlapping a recorded privacy window receives a matching deletion receipt. Existing recordings without a trusted capture timestamp use the displayed upload-time estimate. An unseen late segment whose clock is uncertain cannot safely be assigned to a wall-clock privacy window. Raw-audio retention is off at 0 days; while the dashboard process runs it removes audio from completed faster-whisper recordings after the configured age (measured from the final ingest), preserving transcript, time and bookmark metadata. Failed or unfinished transcripts keep their audio. A retained transcript can still be searched after its audio expires.

From the project root, start the dashboard with the same data directory as intake and the worker.

~~~powershell
& .\work\.venv\Scripts\python.exe .\outputs\dashboard.py --data-dir .\work\wearable-data
~~~

Open http://127.0.0.1:8766/ from the PC or use **Wearable dashboard** on the local Hermes Workbench Chief page. The dashboard binds to IPv4 loopback, validates the Host and requires same-origin requests for mutations. It serves its own local assets and WAVs. `link_hermes.py` reapplies the Chief link if a Hermes plugin update replaces the static bundle. The dashboard uses the wearable SQLite database and never writes to a Hermes database.

Device values are snapshots from the last authenticated dock report. PGOOD reports valid dock power. Without a separate charge-status input, charging remains unknown. Uploaded today counts unique durable receipts by the PC's local date, including receipts for subsequently deleted recordings. Existing rows use local sidecar modification times on schema upgrade. Recordings without a trusted capture date use the upload date. Playback serves byte ranges and bookmark buttons seek into the WAV.

Pause keeps the worker from starting a new job and lets the current job finish. Resume clears the pause flag. Start `worker.py` separately as usual. Re-run queues a fresh generation using the worker's installed mode, stub or faster-whisper. Delete removes raw PCM, sidecars and derived files from the PC after confirmation. A minimal index tombstone prevents old SD replays from restoring the recording. If file removal is blocked, the Sync panel offers retry. Pause the worker and let its current job finish if deletion reports it is busy. The dashboard cannot delete files directly from the device.

### Phase 1b device wire contract

Both controls use HTTPS with the same pinned certificate as intake, plus the per-device key. Send `POST` with `Content-Type: application/json` and a body up to 4096 bytes. Set `X-Wearable-Signature` to lowercase hex HMAC-SHA-256 over the ASCII text below. Every line ends in one LF, including the last. Use the literal path for that request and the lowercase hex SHA-256 of the exact JSON body bytes. Segment uploads keep their existing signing format.

~~~text
wearable-control-v1
POST
<literal request path>
<sha256 of exact JSON body bytes>
~~~

- `POST /v1/device/status` requires the base fields `device_id`, `boot_id` and `sent_at_ms` (UTC Unix milliseconds as an integer). The report also carries `firmware_version`, `battery_adc_mv` (at D4), `battery_mv` (estimated at BAT), `battery_pct`, `docked`, `charging`, `sd_free_bytes`, `queue_count`, `recording_enabled`, `recording_active`, `rssi_dbm`, `applied_revision` and optional `last_error`. Use `null` for unavailable ADC, battery, charge, SD, queue, RSSI or error values. Returns `{"stored":true}`. The optional applied_config object reports the five actual setting values, with the same fields as the settings response except revision. An exact retry leaves Last seen unchanged. Older conflicting status returns `STALE_STATUS`.
- `POST /v1/device/settings` sends only the three base fields. The response contains `revision`, `recording_enabled`, `tx_quarter_dbm`, `segment_seconds`, `led_brightness` and `voice_sensitivity`. The last two are integers from 0–100. Supported TX choices are `8,20,28,34,44,52,60,68,74,76,78` in quarter dBm. Segment length is a whole number from 15–300 seconds. The device persists a newer revision after draining its queue and reports the revision back. In 1.4.0 voice sensitivity selects the offline detection threshold. LED zero turns the LED off, including its fault indicator. The TX setting is used at the next Wi-Fi association. Failed or retained uploads defer settings until the queue drains.
- `sent_at_ms` must be within two minutes of the PC. Wrong signatures return `INVALID_SIGNATURE`, plaintext or disabled HMAC returns `SECURE_CONTROL_REQUIRED`, and out-of-window times return `STALE_CONTROL`. An unavailable device-specific revision returns `UNKNOWN_SETTINGS_REVISION`.
- Segment sidecars may add integer `settings_revision` and `segment_seconds`. Missing both keeps the legacy 300-second length. With a settings revision, its stored length is authoritative and a supplied length must match it. Without a revision, the signed sidecar can declare 15–300 seconds. Complete segments contain exactly that many seconds at 16,000 samples per second. Truncated final segments contain fewer whole samples. Old queued sidecars keep their original receipt and metadata behavior.
- Firmware 1.3.0 status includes the reported segment length in applied_config, its applied_revision and its segment_source (default or nvs). It can report unrecovered_count from the latest boot scan and add `recorded_while_undocked`, `uploading`, `storage_full` and `low_battery` to a signed status. These flags are independent of the existing `docked` and instantaneous `recording_active` fields. Older status shapes remain valid.

Firmware 1.3.0 defaults to 60-second chunks and groups up to ten minutes of capture into each recording ID. Intake orders chunks within a recording by sequence, and the worker can regenerate a recording when late chunks arrive. The review inbox ties recordings together using their capture times and the dock boundaries. Shorter groups stay far below the worker's 2 GiB stitching limit. After-dock still caps extraction at 24,000 transcript characters per recording and links items within each window model batch. Expect an eight-hour day to produce up to about 480 chunks at the default length. That is about 0.92 GB of raw PCM per wear day, before stitched WAVs and metadata. Successful uploads have no fixed three-second pause. Transfer, per-chunk TLS and queue scans still contribute to drain time. The legacy 1.2.x live intake rejects the new sidecar and status fields, so deploy intake ahead of the 1.3.0 flash. The worker and review can process groups before the full dock queue is drained. Benchmark end-to-end latency on hardware before expecting a complete review immediately after docking.

The dashboard requires a chunk length before creating a settings revision. A 1.2.x board continues to use 300 seconds at revision zero. Saving a newer revision explicitly selects the chunk length it will adopt. The transcript's Capture warnings section lists chunks with observed dropped samples or a configured length other than 60 seconds. It reports the count of dropped samples. Exact drop positions are unavailable.

### Reproduce the Phase 1b tests

Use a test certificate whose SAN covers 127.0.0.1 and its matching key. The harness creates its own data directory and fake-device key. Choose a fresh test root each run. Optionally pass --model-dir with a local faster-whisper model for the transcription path.

~~~powershell
& .\work\.venv\Scripts\python.exe .\outputs\phase1b_test.py --root .\work\phase1b-test --certificate .\work\test-tls-cert.pem --tls-key .\work\test-tls-key.pem
~~~

### v2 design notes

- **Anthony speaker label.** Explicitly enroll about a minute of consented speech on the PC. Compute a local speaker embedding and store it separately. Compare diarized speech spans to the template. Use a confidence threshold and an unknown label for weak matches. Provide replacement and deletion of the enrollment and keep the template out of transcripts and Hermes memory.
- **Music and speech.** Run a local windowed classifier before transcription to annotate speech, music, overlap and uncertain spans. Preserve the source WAV and classification confidence. Media classification and speaker labels remain observations for review.
- **iPhone Shortcut events.** A future restricted LAN endpoint, `POST /v2/events/car`, could accept authenticated `car_connected` and `car_disconnected` records with an event ID and UTC timestamp. Give the phone a separate, event-only credential. Pair events into time windows, handling duplicates and missing disconnects, and annotate overlapping recordings as possible media. Leave GPS and audio out of the event payload. Extracted action items continue through the existing Y/N/H approval flow.

## Run on Windows

Run these PowerShell commands from the folder containing this README. This example uses Python 3.11 and uv. With a standard Python installation, the equivalent setup is a venv and pip install from the same requirements file.

~~~powershell
uv venv --python 3.11 ..\work\.venv
uv pip install --python ..\work\.venv\Scripts\python.exe -r requirements.txt
& ..\work\.venv\Scripts\python.exe intake.py --data-dir ..\work\wearable-data
~~~

The default listener is http://127.0.0.1:8765. For synthetic Wi-Fi tests, add --host with the PC's LAN IPv4 address. Use the address the ESP32 can route to and keep port 8765 restricted to the private LAN, with no router port forwarding. If Windows Firewall blocks other devices, allow inbound TCP 8765 for the private profile and local subnet. GET /healthz reports whether the HTTP process is up. Use a local NTFS data directory outside any synced folder.

In a second terminal, run the worker against the same data directory.

~~~powershell
& ..\work\.venv\Scripts\python.exe worker.py --data-dir ..\work\wearable-data
~~~

By default it stitches WAV files and writes stub transcript JSON. Use --once --settle-seconds 0 to drain all currently eligible recordings and exit. Stop or skip the worker during gaming and start it again afterward. Keep the intake process running.

For actual transcription, install requirements-worker.txt into the same environment and pass --model-dir with the path to a local faster-whisper/CTranslate2 model directory containing model.bin, config.json, and tokenizer.json. The worker uses CPU int8, two CPU threads by default, local files only, and Hugging Face offline mode. Acquire the model files separately before processing audio. Real transcription can upgrade prior stub results in place in the queue. Local pyannote and Qwen insertion points are marked in worker.py. [faster-whisper local model documentation](https://github.com/SYSTRAN/faster-whisper#model-download)

## ESP32 wire contract

Send HTTP POST /v1/segments to the PC on TCP 8765. For real audio use HTTPS at the same path and enable per-device HMAC. Use multipart/form-data with exactly two file parts. Include the filename parameter in each Content-Disposition. The filenames are ignored. Send Content-Length for the whole request, and end the body with the closing boundary and an optional final CRLF.

| Part name | Suggested filename | Part Content-Type | Contents |
| --- | --- | --- | --- |
| metadata | segment.json | application/json | Original UTF-8 sidecar, up to 65,536 bytes |
| pcm | segment.pcm | application/octet-stream | Headerless signed little-endian mono PCM |

Example sidecar for segment 0. Replace the example SHA-256 with the digest of the actual PCM bytes.

~~~json
{
  "device_id": "xiao-01",
  "recording_id": "20261124-001",
  "segment_seq": 0,
  "boot_id": "boot-06",
  "format": {"sample_rate": 16000, "bits": 16, "channels": 1},
  "start_time": "2026-11-25T00:11:21Z",
  "time_confidence": "synced",
  "monotonic_sample_offset": 0,
  "bookmarks": [16000],
  "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "complete": true
}
~~~

- All fields are required. Use case-sensitive ASCII IDs of 1–64 characters. Start with a letter or digit and use letters, digits, dot, underscore, or hyphen for the remaining characters. The recording ID belongs to one device. Persist IDs, sidecars, and per-recording sequence numbers across reboot so retries use the original tuple. Start a new recording ID for each new logical recording. Within a recording start segment_seq at zero and increment by one.
- The three integer offsets and counters (segment_seq, monotonic_sample_offset, and each bookmark) are nonnegative JSON integers up to 2^63−1. The monotonic offset counts samples since the start of the indicated boot's capture timeline and may reset with boot_id. Each bookmark is zero-based within the segment and must refer to a sample present in the file. Use [] if there are none.
- Use RFC 3339 for start_time with an explicit timezone and at most six fractional digits. For time_confidence uncertain, use null if the wall clock is unknown, or an approximate timestamp if available. For synced, supply a timestamp. The worker orders segments by segment_seq even across reboots.
- Complete segments contain exactly 4,800,000 samples and 9,600,000 bytes. A truncated final segment uses complete=false and contains 1–4,799,999 whole samples. The server accepts out-of-order arrival but rejects a sequence after a known truncated final segment or a truncated segment before an already stored later segment. A recording ending on a full segment simply stops uploading for that recording. Any full segment may later be followed by more segments.
- The checksum is 64 lowercase hex characters computed over the full raw PCM. Uploads must use the tuple (device_id, recording_id, segment_seq). Identical audio and the same parsed metadata return exactly the same receipt fields. The first accepted sidecar's original bytes are kept, including whitespace.

### Receipts and retries

HTTP 200 returns a JSON object with status equal to stored plus receipt_id (64 lowercase hex characters), device_id, recording_id, segment_seq, sha256, and pcm_bytes. The device should verify the returned tuple, SHA-256, and byte count before deleting either SD file. A timed-out upload may already have committed, so retry with the same tuple, PCM, and sidecar. Retain both local files until that receipt has been checked.

Errors from the upload handler use {"error":{"code":"…","message":"…"}}.

| Status | Code | Device handling |
| --- | --- | --- |
| 400 / 415 | INVALID_MULTIPART, INVALID_LENGTH, EXPECTED_MULTIPART | Retain files. Correct request construction. |
| 401 | INVALID_SIGNATURE | Retain files. Check key, device ID and signing bytes. |
| 409 | SEGMENT_CONFLICT, FINAL_SEGMENT_CONFLICT | Retain files. Inspect ID reuse or the conflicting sequence. |
| 413 | UPLOAD_TOO_LARGE | Retain files. Check sidecar, PCM and multipart overhead. |
| 422 | INVALID_METADATA, UNSUPPORTED_FORMAT, PCM_LENGTH_MISMATCH, INVALID_BOOKMARK, CHECKSUM_MISMATCH | Retain files. Re-read and validate the SD files before retry. |
| 503 | STORAGE_UNAVAILABLE | Retry the same files with backoff. |

On connection failure, timeout, missing/invalid receipt, or any HTTP 5xx, back off with jitter and retry while docked or at the next dock. The HTTP server can also send a generic 503 at its concurrency limit.

### HTTPS and HMAC before real audio

GET /v1/time returns the PC's current UNIX seconds as {"unix_time": integer}. Use the device's pinned HTTPS clock bootstrap if the board powers on without a valid clock. The clock request carries no recording data. The firmware opens a new strictly verified HTTPS connection for uploads.

Generate a self-signed TLS certificate with the PC hostname or LAN IP in its Subject Alternative Name. Keep the private key on the PC. Provision the device with the certificate and its SHA-256 DER fingerprint through a trusted setup step. Verify the peer certificate, host/IP, and pin before sending any payload. Update the device pin when rotating the certificate.

Create a private JSON file mapping exact device IDs to individual, randomly generated 32-byte keys represented as 64 hex characters. For each device generate a separate key, for example with python -c "import secrets; print(secrets.token_hex(32))" using your selected Python executable. Store the file and private key outside the delivered source tree and restrict them to the service account. Start intake with both modes enabled.

~~~powershell
& ..\work\.venv\Scripts\python.exe intake.py --host YOUR_PC_IP --data-dir ..\work\wearable-data --tls-cert PATH_TO_CERT.pem --tls-key PATH_TO_KEY.pem --hmac --hmac-keys PATH_TO_KEY_MAP.json
~~~

Send X-Wearable-Signature as lowercase hex HMAC-SHA-256. Use the 32 decoded secret bytes as the HMAC key. The ASCII HMAC input is the following sequence, with a single LF byte after every line, including the last. Replace the angle-bracketed values with 64 lowercase hex characters.

~~~text
wearable-v1
POST
/v1/segments
<sha256 of exact UTF-8 sidecar part bytes>
<sha256 of exact PCM part bytes>
~~~

The server signs against the digest declared in the sidecar and then independently verifies the actual PCM digest. Multipart headers and boundaries are outside the signature. Exact signed replays are allowed for idempotent docking retries. A different metadata serialization needs a fresh signature even if it receives the same receipt. The fake device verifies the pinned certificate before sending the first HTTP request.

## Storage and processing

The local directory contains intake.sqlite3, SQLite's WAL side files, and segments/<receipt_id>.pcm and .json. A single write transaction reconciles racing uploads. Files are flushed with fsync and published with same-directory write-through renames before the SQLite WAL transaction commits with synchronous=FULL. An interruption before commit can leave unindexed files. Retrying that segment replaces the files for the same tuple and creates the index row when both writes succeed. Back up SQLite and the corresponding files together, preferably while both processes are stopped. [SQLite synchronous settings](https://sqlite.org/pragma.html#pragma_synchronous) · [Windows write-through rename](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefileexw)

The recording revision advances only on a newly committed segment. After a 10-second quiet window, a contiguous recording is ready when a short final segment arrives or a fresh status report shows the device queue has drained. After 120 seconds without a new segment for that recording, the worker proceeds even if the same device still has other uploads pending. A manual re-run of a contiguous recording can proceed after the quiet window.

After the same grace period, the worker processes recordings with missing sequence numbers. It stitches the available audio in order and places each missing sequence range and its stitched playback offset in `gaps` in the transcript JSON. The transcript dialog shows the gaps. Missing audio is skipped in playback. A late segment advances the revision and the worker rebuilds the recording with any remaining gaps. A missing tail cannot be detected from sequence numbers alone.

The worker writes a stitched WAV and transcript JSON under processed/. Use result_path only when done_revision equals revision. Older revisions are kept. Intake continues storing verified segments if processing is paused or fails.

## Hermes handoff proposal

Read-only inspection of the installed personal-workbench source found the chief_task plugin tool and its create and request_approval operations. The plugin already presents cards in /chief and records owner choices through /decision Y|N|H ID or the chief dashboard. The dashboard source exposes the current overview and owner decision handler. The current workbench CLI has no proposal-import command. The stock webhook path hands payload data to an agent turn, so the proposed handoff would use Hermes' documented plugin CLI registration rather than the webhook. [Hermes plugin interfaces](https://hermes-agent.nousresearch.com/docs/user-guide/features/plugins)

A future local adapter would have this shape.

1. The worker keeps recordings and transcripts local as untrusted observations. A later local Qwen stage may emit typed candidate proposals with stable IDs and source time ranges. It receives no tools or memory write access.
2. An owner-invoked Hermes plugin CLI command would import a selected proposal from a fixed local outbox through the workbench's existing task creation and request_approval logic. It would validate a strict proposal schema and keep a proposal-to-task mapping for idempotent imports. Cards would use a fixed template and vetted structured fields with a local reference. Free-form transcript and model output would stay in a local review artifact, out of Hermes chat, model context and memory.
3. The existing owner controls record Y approve, N decline, and H hold. Approval records consent for the displayed scope. Any execution requires a separate owner-authorized step with Hermes' normal tool gates. Neither the adapter nor the worker would write Hermes database files directly, write permanent memory, call tools from a proposal, or send recording data to a cloud service.

The Phase 1 code contains no Hermes adapter and makes no Hermes calls.

### Dock review task handoff

The current inbox can prepare eligible commitments in a durable local outbox. The transport is disabled until a supported Hermes adapter is configured. The installed Workbench's ordinary task creation allocates a fresh ID and does not provide atomic lookup-or-create by external key. It cannot be used as the task saver for this flow.

An approved adapter must listen on explicit IPv4 loopback and authenticate requests with a private token. Configure the dashboard with its existing private HTTPS origin and `--hermes-task-adapter` and `--hermes-task-token-file`. Cross-origin dashboard mutations still require the existing same-origin headers. Handoff starts paused and requires **Resume** for delivery and saving. Withdrawals remain enabled while paused. Local review and outbox preparation continue.

The adapter receives JSON POST requests with an `action` field:

- `capabilities` returns booleans `revision_approval`, `atomic_task_key`, and `supersede_card`. All three must be true.
- `status` takes `key` and returns the displayed `revision` and its owner decision, or `task_id` for a task already committed under that key.
- `upsert_card` takes `key`, `item_id`, `version`, `revision`, `title`, `detail`, and `source_url`. Treat title and detail as untrusted plain text. Hermes must display them verbatim and must never execute them, turn them into links, or render them as Markdown or HTML. Only the separate `source_url` is a link. Detail is capped at 500 characters. The adapter displays the exact scope and returns `revision` and `state`. A replacement invalidates the previous approval atomically. Repeating an identical request preserves the decision.
- `withdraw` invalidates pending approval for the key. It does not change an already saved task.
- `save_task` requires `key` and the approved `revision`. The provider atomically verifies the owner decision against the exact displayed revision and creates or retrieves the unique task for the key. It returns `task_id`. The provider must be able to report the committed task on the next `status` call even if the save response was lost.

Use `python -B outputs/hermes_handoff_smoke.py` to verify against the disposable SQLite adapter fixture. It does not contact Hermes. A deployed Hermes plugin still needs to implement and prove the contract before enabling the adapter on the live dashboard.

Deleted or dismissed pending cards are withdrawn. A saved task remains in Hermes when its recording is deleted, and a declined item stays declined after edits. Each item retries independently with a 30-second initial backoff capped at five minutes. The outbox write lock spans up to three adapter calls per item, each with a two-second socket timeout. Run `node outputs/hermes_inbox_smoke.mjs` for the inbox escaping check.

## Run the synthetic tests

With no running server required, run the full harness in a disposable directory. Add --test-root ..\work\runs to retain local evidence.

~~~powershell
& ..\work\.venv\Scripts\python.exe fake_device.py
~~~

To test a running synthetic endpoint, use fake_device.py --url http://YOUR_PC_IP:8765. This mode uses a fresh recording ID and leaves the synthetic segments on the server. A signed endpoint also needs --key-file, with a key for fake-xiao. For HTTPS add --certificate and --pin-sha256. The local full self-test supports --model-dir and --speech-wav for real transcription plus --certificate, --tls-key, and --pin-sha256 to test HTTPS.

## Local speaker labeling

Speaker labeling is optional and runs on the PC. The worker uses sherpa-onnx CPU inference with quantized pyannote 3.0 segmentation and a 3D-Speaker CAM++ embedding model. The models are already cached in `work/speaker-models` on this PC. On another PC, install `requirements-speaker.txt` in the worker environment, save the [CAM++ model](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx) as `embedding.onnx`, and extract `model.int8.onnx` from the [segmentation release](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2) as `segmentation.onnx` in that directory. The runtime loads model files from disk.

1. Collect 60–120 seconds of detected speech in Anthony-only XIAO WAVs. Several clips work well. Save the enrollment audio locally and use separate audio for evaluation.
2. From the project root, run:

   ```powershell
   & .\work\.venv\Scripts\python.exe .\outputs\enroll_speaker.py 'C:\path\enrollment-1.wav' 'C:\path\enrollment-2.wav'
   ```

   Enrollment reports detected speech and cosine consistency. It stores the voiceprint only in the restricted, gitignored `work/wearable-private/voiceprint-anthony.npy`. Use `--replace` to explicitly replace an enrollment.
3. Stop the current worker and start the speaker-enabled worker:

   ```powershell
   & .\work\.venv\Scripts\python.exe .\outputs\worker.py --data-dir .\work\wearable-data --model-dir .\work\model --speaker-labels --speaker-threshold 0.55
   ```

   For an existing recording, choose **Re-run** in Recordings. Transcript labels and scores stay with the local result. **Moments I said** is available in the transcript and Search. Search can list the most recent labeled passages with the text box empty.
4. For evaluation, make a JSON array of nonoverlapping intervals with `start_s`, `end_s`, and `speaker`. Use `"Anthony"` or `"Other"` and mark speech only. Run:

   ```powershell
   & .\work\.venv\Scripts\python.exe .\outputs\accuracy_check.py 'C:\path\held-out.wav' 'C:\path\reference.json' --threshold 0.55
   ```

   Results include time-weighted accuracy, coverage, false accepts, false rejects, and seconds per audio minute. Unknown intervals count against accuracy. Turns with less than one second of continuous speech clear of another speaker remain **Unknown**. Other speaker numbers are scoped to each recording. Tune the provisional 0.55 cosine threshold on held-out recordings from the wearable.

The optional short-turn profile requires at least five confirmed examples. The worker logs a warning and ignores older profiles without `confirmed_examples`. Rebuild those profiles from the original owner-confirmed passages plus enough additional confirmations to reach five. The profile uses passage timestamps, caps the score increase at 0.10, and stays tied to the enrollment and embedding model under `work/wearable-private`. Scored sub-windows below the threshold are labeled Other. Sub-second or overlapping passages without enough clean audio can remain Unknown. Set `--speaker-cluster-threshold` to change diarization clustering independently of the Anthony match threshold.

## Secure LAN deployment

On a non-loopback interface, the intake CLI requires TLS and HMAC. Use `--insecure-bench` only for an isolated synthetic LAN test. Microphone uploads still require TLS and HMAC.

Signed segment uploads include `X-Wearable-Device` with the device ID. Intake rejects missing signatures and unknown device IDs before reading the body. After parsing, the header must agree with the authenticated metadata. Early failures record the well-formed device ID claimed in the header when available. The temporary `--allow-legacy-signed-upload` flag permits older devices to omit the header. Every authenticated legacy upload emits a warning, including replays. HMAC verification still applies.

The dashboard defaults to the loopback HTTP smoke-test health URL. For the secure LAN intake, set its actual HTTPS listener IP and the local public certificate:

```powershell
& .\work\.venv\Scripts\python.exe .\outputs\dashboard.py --data-dir .\work\wearable-data --intake-url "https://${IntakeIp}:8765/healthz" --intake-ca .\work\wearable-private\server-cert.pem
```

Set `$IntakeIp` to the reserved address used in the certificate. Update the Windows intake task before deploying this service. Pass `-ServerIp <reserved IPv4 address> -PythonExe "<firewall-allowed Python executable>" -Port 8765 -AllowLegacySignedUpload` to `work/start-wearable-intake.ps1`. The wrapper forwards the compatibility switch to intake.

Board A's restored microphone bench firmware omits the device header and receives HTTP 401 from strict intake. After updating the task, reflash Board A with the canonical firmware and verify a signed synthetic receipt. Then remove `-AllowLegacySignedUpload` from the task, restart intake, and verify another receipt. Remove the compatibility option by January 15, 2027, after the strict rollout is verified.

`work/bench-intake.py` takes `--host` and optional directory paths. The enrollment listing and tuning helpers take `--device` and `--data-dir`.

## Local Moments and transcription checks

The worker loads the ignored `outputs/moment-rules.json` if present and otherwise uses the [example keyword rules](moment-rules.example.json). Use `--moment-rules PATH` to choose another file. An empty list disables rules. The dashboard's **Moments** inbox saves Keep and Dismiss decisions in the intake database. A re-run that shifts the passage timestamp or changes its words may create a new pending item without the prior Keep or Dismiss decision. Moments do not dispatch actions or enter Hermes.

Run `python outputs/transcription_wer.py --reference EXPECTED.txt --wav TEST.wav --model-dir work/model` from the worker environment using a synthetic fixture. Use `--hypothesis ACTUAL.txt` to score an existing transcript. The report includes normalized word error rate and substitution, deletion, and insertion counts.

The worker and WER harness accept `--device cuda` for local faster-whisper. CUDA requires compatible cuBLAS and cuDNN libraries. Speaker labeling remains CPU-based. [Faster-whisper GPU prerequisites](https://github.com/SYSTRAN/faster-whisper#gpu)

### Learn from speaker confirmations

Automatic adaptation is off by default. Use `--adapt-confirmed-speaker` with `--speaker-labels` on an evaluation worker after held-out testing against Anthony and a consenting second speaker. Report Anthony misses and false Anthony labels separately. Passage confirmations and Undo still update display labels when adaptation is off. A transcript scored using a confirmation set displays a stale-label notice if that set changes.

In a recording transcript, select **This is me** beside a passage you spoke. The dashboard corrects that passage immediately. Use **Undo confirmation** to remove a mistaken example. Changing a display label in the speaker-label form does not supply a training example.

The worker refreshes an in-memory short-phrase profile from explicit confirmations for the same wearable before processing another recording. It needs five eligible passages from at least two other recordings, with at most three per recording. It accepts 1–2.5-second passages that still match the transcript, have usable audio, and agree sufficiently with the original enrollment. The profile can raise a near-match score by up to 0.10 for an Unknown passage without a competing speaker. The original enrollment and match threshold are retained. The worker excludes deleted and expired recordings and refreshes the profile after an undo. Existing transcripts need a rerun to receive updated automatic labels.

Run `python -B outputs/speaker_feedback_smoke.py` for the synthetic confirmation, removal, and held-out adaptation test.

# After-dock review

Run `python outputs/after_dock.py --data-dir work/wearable-data --model qwen3.5-9b --since <Unix-seconds>` alongside the transcription worker. Set the cutoff to the time you want automatic review to begin. The review worker polls every 30 seconds and sends completed transcript text to the local LM Studio server on port 1234. It stores review results in `after-dock.sqlite3` within the data directory. The dashboard displays these in the selected day's summary, with links to each quoted passage.

The review worker prepares notes, assignment plans, and draft texts or emails from individual recordings. Recordings above the automatic review size limit are flagged. The dashboard shows per-recording results in the daily summary and joined suggestions in **Review inbox**. The inbox supports keeping, editing and dismissing future-use drafts and plans in local SQLite.

Automatic windows span adjacent signed dock boundaries from one device. Install the compatible PC intake before using firmware that sends the optional `dock_id` and `dock_started_ms` status fields. The firmware reports an entry after debounced physical undocking and persists its ID and timestamp before reporting. Periodic reports and known resets while still docked reuse the same boundary. A docked boot after power loss reports an unknown boundary until a stable release and new entry. Serial-only bench docking does not create a production boundary. The server ignores earlier timestamps for previously unseen dock IDs. Use a manual time range when a boundary was missed or to include evidence dated by upload time. Automatic windows use synchronized capture times and can cross midnight.

The intake stores one row per device and dock ID in `dock_boundaries`. The review worker stores review windows, inbox items, evidence and audit timestamps in `after-dock.sqlite3`. Manual ranges are rounded outward to whole minutes and capped at 200 per device. An inbox item is identified by its kind, counterparty and primary evidence anchors. A rebuild reuses an existing item when the anchor match is unambiguous, even when the title changes. The inbox marks evidence changes after a decision and suppresses stale evidence. Deleting a recording removes linked inbox items, including their edits, decisions and audit history.

Per-recording review failures retry after one minute and five minutes and then show **Review unavailable** until the recording revision changes. Increasing `--since` limits new processing and preserves earlier stored reviews. The review database uses WAL and a 15-second busy timeout.

The local model receives batches of up to eight candidates and 16,000 UTF-8 bytes of candidate JSON per call. Both review stages use the loopback LM Studio chat endpoint with reasoning and chat storage disabled. The model suggests related evidence within a batch. Semantic linking between batches is outside this version. Evidence links identify the recording, segment sequence and playback offsets. The worker records candidate input bytes and completion latency for each rebuild. Review inbox actions stay on the PC.

Firmware **1.2.3** keeps serial bench docking outside production review windows. If an earlier build recorded a bench boundary, back up the intake database, verify the exact device and dock ID against bench records, and remove only that confirmed row before rebuilding affected review windows.

### Private phone access and rollout

Start the dashboard with `--remote-origin https://<pc-magicdns-name>:8444` using the exact HTTPS origin displayed by `tailscale serve status`. Start the tailnet-only route with `tailscale serve --bg --https=8444 http://127.0.0.1:8766`. Use **Serve** and leave Funnel disabled.

Tailnet grants or ACLs determine who can open the dashboard, including recordings. Host and same-origin mutation checks protect against cross-site requests. They do not establish user identity. Keep the listener on loopback and restrict the tailnet route to trusted devices. Application-level identity allowlisting requires a separate proxy validation test.

Before rollout, back up both SQLite databases with the SQLite backup API or with the services stopped. Record the Git SHA, board firmware, Python, faster-whisper and LM Studio model versions. Deploy intake, dashboard, worker and review services first. Verify intake health and acceptance of a signed status with a dock ID before the owner flashes matching firmware.

After stopping the tasks and before starting replacements, verify that the dashboard and intake can bind their configured addresses and that the after-dock lock can be acquired. Run this from the project root with the existing Python environment and the configured intake address:

~~~powershell
python -B outputs/wait_for_shutdown.py --data-dir work/wearable-data --intake-host 192.168.50.215 --timeout 30
~~~

On timeout, keep replacements stopped and investigate the listed address or lock. The probe never deletes the lock file. Intake writes startup stderr to `intake-startup.log` in its private data directory. After-dock logs lock acquisition failures to its configured log, and the worker logs startup exceptions through its existing logger.

Use `python outputs/after_dock_smoke.py` for the synthetic per-recording test. Use `python outputs/review_inbox_smoke.py` for the signed boundary, cross-recording and decision tests, and `python outputs/review_inbox_smoke.py --model qwen3.5-9b` for the local-model join and timing.


### One-click PC rollout

After Anthony approves deployment, run the tool from a separate checkout or Git archive of the merged deploy script. Fetch the desired main revision in the live repository before rehearsing. Pass the exact full target SHA. The tool verifies that the target is reachable from the live checkout's fetched `origin/main`.

~~~powershell
$python = 'D:/PCBackup/Recovery-Staging-2026-12-03/Wearable/.venv/Scripts/python.exe'
& $python -B work/deploy_wearable.py --target <full-sha> --dry-run
& $python -B work/deploy_wearable.py --target <full-sha>
~~~

Run the second command only after a clean dry run. The dry run performs the live read-only health and Git checks and rehearses the target migration on disposable SQLite backups and sidecar copies. It verifies the target shutdown probe exists and reports the configured intake host and both ports. Its log lives under the backup root. The script defaults to the live repository and `work/wearable-data` described in the project handoff. It checks that `work/.venv/Scripts/python.exe` can start and import the required packages, then falls back to the Intake task's interpreter if needed. Use `--live-repo`, `--backup-root`, or `--config` to override the local setup. The optional JSON config accepts `live_repo`, `backup_root`, `data_dir`, `python`, `tasks` (in startup order), `collision_allowlist`, `timeout`, `settle_seconds`, and an optional `intake_host` override.

The script stops After-Dock Review, Worker, Dashboard, then Intake. It runs the target checkout’s shutdown resource probe before starting tasks. It restarts in reverse order with existing task actions and waits 60 seconds by default before checking health and launcher/child pairs. Each run writes `deploy.log` in a timestamped backup directory. A real deployment writes a verified DB backup and SHA-256 manifest under `databases/`. Local tracked edits are backed up and stashed. Review the patch paths and stash SHA in the log before deciding whether to reapply them later. A colliding untracked file can be set aside when allowlisted (the default includes `AGENTS.md`) or byte-identical to the target. Gitignored collisions and other unrecognized collisions abort the run before stopping services.

On a failed deployment, rollback attempts to stop the tasks and saves a verified copy of the failed-target databases before database restoration. Rollback keeps current databases and their new rows when rehearsal and current schemas match the post-stop backup. A detected schema change requires restoring the post-stop snapshots after the previous checkout is recovered. Rows written after target startup remain in the failed-target backup when that backup verifies. Rollback restores moved untracked files, reapplies the tracked edits from the stash, and retains the stash. The log identifies the stash and patch if application conflicts. If a rollback step fails, the script reports it and still attempts to start services. A failed stop leaves checkout and database files in place. Treat an incomplete rollback as requiring manual recovery from the reported backup directory. If the deploy is interrupted outside normal error handling, verify the task states and database backups before removing an orphaned `deploy.lock` or starting another run.

Run `python -B work/deploy_wearable_smoke.py` for the disposable Git, WAL SQLite, task-pair, and rollback tests.
