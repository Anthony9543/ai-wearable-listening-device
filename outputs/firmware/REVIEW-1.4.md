# PR #6 review verification

Use the same owner-led Board A procedure in BENCH-1.4.md. After merge, back up the PC databases and deploy the compatible intake, dashboard and workers first. Verify that pinned HTTPS /v1/time advertises protocol 2 with both pcm_s16le and ima_adpcm. Then regenerate the paired private sketch with Prepare-Config.ps1 and let Anthony flash it. A legacy time endpoint leaves the new firmware's queue on SD.

The drain prioritizes complete recording groups that contain likely speech, with newest speech groups first and sequence order within each group. Quiet groups follow. A sealed recording can publish as partial after queue grace when a fresh report confirms the queue is empty or identifies a terminal rejection for that recording. Late arrivals build a newer revision.

The worker defaults to deferring analysis while signed status or recent intake activity shows a drain. Use --no-defer-during-drain to opt into incremental analysis during sustained uploads. Boot-relative timestamps are signed. Authenticated clocks are scoped to device and boot, and offset jumps over five seconds are logged and retained for diagnosis without replacing the accepted offset. Older recordings without a usable clock are ordered by boot and recording sequence between dated neighbours when possible.

A corrupt persisted recording seal quarantines no audio. The firmware skips that group, logs the error and keeps draining the others. An unreadable open chunk leaves intact siblings eligible for upload. A recovered chunk without a complete speech score is marked unknown.
