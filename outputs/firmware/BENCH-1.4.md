# Firmware 1.4.1 bench acceptance

Deploy the matching local intake and worker after merge and database backups. Use a disposable data directory with synthetic inputs for bench acceptance. Anthony provisions and flashes the paired sketch. Keep the existing flash partitions, pairing and private Config.h.

Optional firmware. The PC must run merged PR #7 or later before flashing 1.4.1. The PR #6 PC rejects the bad-seal-groups status field.

## Boot and capture

Select XIAO_ESP32S3 with OPI PSRAM and open Serial Monitor at 115200 baud. With no saved settings revision, production should print:

```text
Reset reason: <reason>
Ready. Continuous microphone mode.
Capture settings: segment_seconds=60 revision=0 source=default microphone_dma_ms=2167 codec=ima_adpcm
Firmware 1.4.1. Free heap=<bytes> PSRAM free/total=<bytes>/<bytes> SD free/total=<bytes>/<bytes> bytes
PDM running: free heap=<bytes> internal DMA free=<bytes> largest=<bytes> bytes
```

The PDM line follows an undock and indicates successful mic startup. The last two lines contain measured resource values. A saved revision reports its actual settings and source. Provision with `-PcmCodec` for the lossless PCM fallback. Two seconds of stable D0 assertion or release are required by default. USB bench serial overrides remain explicit bench controls.

1. Dock long enough to establish the authenticated clock. Undock and play offline synthetic speech with silent intervals and a click train. Run past two chunk boundaries. Check `Capture dropped=0`, `max_score_us`, `max_encode_us`, and `max_fsync_us`. Record the largest DMA block and longest measured stall. Check playback across the chunk boundaries.
2. Dock with a stable input. Record elapsed time from dock to the first cached speech transcription and to the last durable receipt. Collect the scan, KiB/s, reuse, connect-attempt, disconnect-reason, and time-to-IP lines. Verify that likely speech chunks lead the queue, quiet chunks drain afterward, and the queue reaches zero.
3. Save an explicit TX setting in the disposable dashboard while data is queued. Verify the next dock-start settings fetch applies it on that dock if the driver supports it. Check the reported effective TX and verify the queue continues to drain. Keep the provisioned ID and credentials private.
4. Interrupt power during an upload, then restore power and dock. Verify that the same immutable chunk receipt can be replayed, the persisted final sequence is accepted, and the queue drains without duplicate receipts. A separate power interruption during capture should recover all intact ADPCM blocks. Check that the worker publishes a new sealed recording only once all sequences are present.
5. Repeat with a representative padded 16-hour synthetic queue. Pass the speech target when the first useful speech transcription exists within five minutes of docking. Pass the full-drain target when the last durable receipt arrives within 30 minutes. Record whole-drain throughput, time spent waiting on clock and Wi-Fi, and whether the worker was active throughout.

A 16-hour recording produces about 478 MB of ADPCM at the default block size, so the 30-minute target needs roughly 259 KiB/s of average payload throughput plus headroom for control traffic and retries. The localhost test measures the local receive and processing path. The Wi-Fi and DMA targets require Board A measurements.

## Failure investigation

The board logs DNS, TCP connect, TLS handshake or pin, HTTP response, and clock adjustment separately. Chunks recorded before a valid clock sync keep their uncertain timestamp and monotonic sample offset. The intake log records request-to-first-body-byte time, body receive rate, post-receive time, active uploads, open sockets and peer disconnect or server read timeout. It closes idle keep-alive connections after 15 seconds and interrupts a body after 15 seconds without progress or ten minutes total.

Interrupted requests retry the entire signed chunk. Resuming individual byte ranges would need authenticated partial state, quotas, cleanup, and a validated final digest before publication. The shorter compressed chunks reduce retransmit cost. TLS pinning and per-request HMAC remain required. Each live upload connection pins the server during its handshake, and each request on that connection has its own signature.
