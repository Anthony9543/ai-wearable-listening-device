"""Exercise production-sized synthetic chunks in disposable intake and review DBs."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import wave

from fastapi.testclient import TestClient

from dashboard import create_app as dashboard_app
from device_control import SettingsPatch
from fake_device import Device, TEST_KEY, changed, segment
from intake import create_app
from phase1b_test import DEVICE
from protocol import ENDPOINT, RATE, SAMPLE_BYTES
from review_inbox import audio_evidence, inbox_db, queue_dock_windows
from review_inbox_smoke import report
from storage import Store
from worker import next_job, stitch

SECONDS = 60
CHUNK_BYTES = SECONDS * RATE * SAMPLE_BYTES


def check(root):
    start = int(time.time()) - 3 * 3600
    stamp = int(time.time() * 1000) - 100
    device = Device("http://testserver", TEST_KEY)
    store = Store(root)

    def capture(group, seq, seconds=SECONDS, **extra):
        name = f"mic-synthetic-{group}"
        block = (1 + seq + group).to_bytes(2, "little")
        audio = block * (seconds * RATE)
        offset = group * 600 + seq * SECONDS
        at = datetime.fromtimestamp(start + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        audio, raw = segment(name, seq, device=DEVICE, complete=seconds == SECONDS, speech=audio)
        return audio, changed(raw, start_time=at, monotonic_sample_offset=offset * RATE,
                              segment_seconds=SECONDS, dropped_samples=2040 if group == 0 and seq == 1 else 0, **extra)

    with TestClient(create_app(root, {DEVICE: TEST_KEY}), base_url="https://testserver") as client:
        def send(audio, raw, expected=200, code=None):
            body, headers = device.multipart(audio, raw)
            response = client.post(ENDPOINT, content=body, headers=headers)
            assert response.status_code == expected, response.json()
            if code:
                assert response.json()["error"]["code"] == code
            return response.json()

        opening = {"dock_id": "earlier-dock", "dock_started_ms": (start - 30) * 1000}
        closing = {"dock_id": "later-dock", "dock_started_ms": (start + 1500) * 1000}
        assert report(client, stamp, **opening).status_code == 200
        production = {"firmware_version": "1.3.0", "recorded_while_undocked": True, "uploading": True,
                      "storage_full": True, "low_battery": True, "queue_count": 22,
                      "segment_source": "default", "unrecovered_count": 2,
                      "applied_config": SettingsPatch(segment_seconds=60).model_dump()}
        assert report(client, stamp + 1, **closing, **production).status_code == 200
        assert report(client, stamp + 1, **closing, **production).status_code == 200

        first = capture(0, 0)
        send(*capture(0, 0, settings_revision=0), 422, "SEGMENT_SETTINGS_MISMATCH")
        send(first[0], changed(first[1], segment_seconds=301), 422, "INVALID_METADATA")
        send(first[0], changed(first[1], segment_seconds=61), 422, "PCM_LENGTH_MISMATCH")
        send(first[0], changed(first[1], complete=False), 422, "PCM_LENGTH_MISMATCH")

        for group, count in enumerate((10, 10, 2)):
            for seq in (1, 0, *range(2, count)):
                seconds = 5 if group == 2 and seq == 1 else SECONDS
                send(*capture(group, seq, seconds))
        receipt = send(*first)
        assert receipt["pcm_bytes"] == CHUNK_BYTES
        assert send(*first) == receipt
        drained = {**production, "uploading": False, "queue_count": 0}
        assert report(client, stamp + 2, **closing, **drained).status_code == 200

        with store.connect() as db, inbox_db(root) as inbox:
            status = json.loads(db.execute("SELECT payload FROM device_status").fetchone()[0])
            for field in ("recorded_while_undocked", "storage_full", "low_battery"):
                assert status[field] is True
            assert status["uploading"] is False
            assert status["segment_source"] == "default" and status["unrecovered_count"] == 2
            assert db.execute("SELECT count(*) FROM segments").fetchone()[0] == 22
            assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 3
            queue_dock_windows(db, inbox)
            windows = inbox.execute("SELECT kind,start,end FROM review_windows").fetchall()
            assert [tuple(row) for row in windows] == [("dock", start - 30, start + 1500)]
            spans = audio_evidence(root, db, DEVICE, "mic-synthetic-0", 10, [
                {"start_s": 59, "end_s": 61, "speaker": "Anthony", "text": "Synthetic boundary evidence."},
            ])
            parts = spans[0]["segments"]
            assert [part["segment"] for part in parts] == [0, 1]
            assert [part["capture_start"] for part in parts] == [start + 59, start + 60]

        job, rows = next_job(store, 0, False)
        assert job["recording_id"] == "mic-synthetic-0"
        assert [row["segment_seq"] for row in rows] == list(range(10))
        wav_path = root / "synthetic.wav"
        stitch(store, rows, wav_path)
        with wave.open(str(wav_path), "rb") as wav:
            assert wav.getnframes() == 10 * SECONDS * RATE
            wav.setpos(SECONDS * RATE - 1)
            assert wav.readframes(2) == bytes((1, 0, 2, 0))

        legacy = segment("legacy-five-minute", device=DEVICE)
        assert send(*legacy)["pcm_bytes"] == 5 * CHUNK_BYTES
        assert report(client, stamp + 3, **closing).status_code == 200
        with store.connect() as db:
            status = json.loads(db.execute("SELECT payload FROM device_status").fetchone()[0])
            assert not {"recorded_while_undocked", "low_battery", "segment_source", "unrecovered_count"} & status.keys()

    origin = "http://127.0.0.1:8766"
    with TestClient(dashboard_app(root), base_url=origin) as dashboard:
        headers = {"Origin": origin, "X-Wearable-Dashboard": "1"}
        path = f"/api/devices/{DEVICE}/settings"
        missing = dashboard.put(path, json={"expected_revision": 0, "led_brightness": 70}, headers=headers)
        assert missing.status_code == 422
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM device_settings").fetchone()[0] == 0
        response = dashboard.put(path, json={"expected_revision": 0, "led_brightness": 70,
                                            "segment_seconds": 60}, headers=headers)
        assert response.status_code == 200 and response.json()["segment_seconds"] == 60
        assert response.json()["revision"] == 1
        for recording, warning in (("mic-synthetic-0", (1, 60, 2040)), ("legacy-five-minute", (0, 300, 0))):
            response = dashboard.get(f"/api/recordings/{DEVICE}/{recording}/transcript")
            assert response.status_code == 200, response.json()
            seq, length, dropped = warning
            assert response.json()["capture_warnings"] == [
                {"segment_seq": seq, "segment_seconds": length, "dropped_samples": dropped}
            ]

    print("PASS 22 synthetic chunks, strict lengths, receipts, legacy intake, stitching and dock evidence")
    print("PASS explicit first chunk-length setting and per-chunk capture warnings")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="wearable-production-smoke-") as scratch:
        check(Path(scratch))
