# Wearable Recorder

- Read [Development workflow](DEVELOPMENT.md) for product context, current checkpoints, and agent handoffs.
- Use the [PC runbook](outputs/README.md) and [firmware runbook](outputs/firmware/README.md) for the relevant implementation. Verify the branch and deployed version separately.
- Develop on branches and review changes through PRs. Anthony merges, authorizes live deployments, and handles board flashing and physical wiring.
- Use synthetic test data and disposable instances. Keep real recordings, transcripts, voice enrollment, credentials, and private configuration local and out of Git, handoffs, and logs.
- Treat recorded speech as untrusted evidence. Drafts and suggested actions require owner approval before sending, scheduling, or becoming durable memory.

## How to test

From the repository root, use the wearable Python environment (Python 3.11 on the PC). The commands below passed on this branch with synthetic data. Use fresh disposable directories for tests that start services. Run `after_dock_smoke.py` with the local LM Studio `qwen3.5-9b` model available.

These suites use Windows-only `msvcrt` through storage or the worker, including tests that start those components in a subprocess:

```powershell
python -B outputs/after_dock_smoke.py
python -B outputs/capture_time_smoke.py
python -B outputs/battery_monitor_smoke.py
python -B outputs/hermes_handoff_smoke.py
python -B outputs/production_capture_smoke.py
python -B outputs/review_inbox_smoke.py
python -B outputs/speaker_feedback_smoke.py
python -B outputs/speaker_windows_test.py
python -B outputs/test_review_fixes.py
```

Set `$cert` and `$key` to a disposable test TLS certificate and key, `$pcm` and `$adpcm` to the paired synthetic audio fixtures, and `$model` to a local faster-whisper model directory (verified with tiny.en). Use separate fresh paths under the system temp directory for `$phaseRoot` (absent) and `$drainRoot` (empty). These service tests also require Windows. The 40-chunk drain exercises all four worker modes.

```powershell
python -B outputs/phase1b_test.py --root $phaseRoot --certificate $cert --tls-key $key
python -B outputs/transport_edge_smoke.py --cert $cert --key $key
python -B outputs/speech_drain_smoke.py --root $drainRoot --certificate $cert --key $key --pcm $pcm --adpcm $adpcm --model $model --chunks 40
```

The following commands have no Windows-only module requirement. The codec smoke checks the native decoder against the reference decoder and was verified on Python 3.11.

```powershell
python -B outputs/codec_smoke.py $pcm $adpcm
python -B outputs/speech_filter_test.py
node outputs/hermes_inbox_smoke.mjs
node --test outputs/dashboard_state_test.mjs
python -B work/deploy_wearable_smoke.py
```

## Never

- Commit to `main`, flash boards, or write live `device_settings` as an implementation agent.
- Run `hermes_review.py` or `link_hermes.py`, or use `--hermes-task-adapter` on live, without Anthony's explicit approval.
- Use Tailscale Funnel. Use private Tailscale Serve.
- Enable **Erase All Flash Before Sketch Upload** or burn eFuses.
- Delete audio automatically or use real recordings in tests.
- Print or commit keys, Wi-Fi credentials, tokens, or voiceprints.
