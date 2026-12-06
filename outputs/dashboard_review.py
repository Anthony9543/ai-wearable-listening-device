"""Local retention and health aggregation. Only the wearable store is mutated."""
from collections import Counter
from datetime import datetime
import re
import time

from protocol import RATE, SAMPLE_BYTES
from storage import file_lock, stable_id


def alerts(devices):
    now = time.time()
    results = []
    for device in devices:
        status = device["status"] or {}
        seen = max(device["seen_at"] or 0, device.get("last_upload") or 0)
        if now - seen >= 86400:
            results.append({"device": device["id"], "code": "NO_SYNC_24H"})
        free = status.get("sd_free_bytes")
        if free is not None and free < 128 * 1024**2:
            results.append({"device": device["id"], "code": "SD_NEARLY_FULL"})
        battery = status.get("battery_pct")
        if battery is not None and battery <= 15:
            results.append({"device": device["id"], "code": "LOW_BATTERY"})
    return results


def retention(store, purge):
    now = time.time()
    with store.connect() as db:
        pending = db.execute("SELECT device_id,recording_id FROM deleted_recordings WHERE purged=0").fetchall()
    for key in pending:
        try:
            purge(store, *key)
        except Exception:
            continue  # A busy worker or open playback handle is retried later.
    try:
        with file_lock(store.root / "recording-edit.lock"):
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                days = db.execute("SELECT retention_days FROM dashboard_policy WHERE id=1").fetchone()[0]
                if days:
                    db.execute(
                        """INSERT OR IGNORE INTO pruned_audio(device_id,recording_id)
                           SELECT device_id,recording_id FROM recordings r
                           WHERE changed_at<=? AND done_revision=revision AND result_engine='faster-whisper'
                             AND result_path IS NOT NULL AND NOT EXISTS(SELECT 1 FROM deleted_recordings d
                                 WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id)""",
                        (now - days*86400,),
                    )
                jobs = db.execute("SELECT device_id,recording_id FROM pruned_audio WHERE purged=0").fetchall()
            for job in jobs:
                with store.connect() as db:
                    ids = db.execute(
                        "SELECT receipt_id FROM segments WHERE device_id=? AND recording_id=?", tuple(job)
                    ).fetchall()
                try:
                    for row in ids:
                        for suffix in (".pcm", ".pcm.tmp"):
                            (store.segments / (row["receipt_id"] + suffix)).unlink(missing_ok=True)
                    root = store.root / "processed"
                    folder = root / stable_id(*job)
                    if folder.is_dir() and not folder.is_symlink() and folder.resolve().parent == root.resolve():
                        for path in folder.glob("*.wav*"):
                            if path.name.endswith((".wav", ".wav.tmp")):
                                path.unlink(missing_ok=True)
                except OSError:
                    continue
                with store.connect() as db:
                    db.execute("UPDATE pruned_audio SET purged=1 WHERE device_id=? AND recording_id=?", tuple(job))
    except OSError:
        return


def summary(recordings, texts, device):
    today = datetime.now().date()
    tokens = Counter()
    people = set()
    ignored = {"about", "after", "again", "could", "going", "really", "there", "their", "these",
               "think", "those", "today", "would", "which", "should", "where", "while", "right"}
    for recording in recordings:
        if recording["device_id"] != device or datetime.fromtimestamp(recording["timestamp"]).date() != today:
            continue
        for span in texts.get(recording["recording_id"], ()):
            people.add(span["speaker"])
            tokens.update(w for w in re.findall(r"\b[a-zA-Z]{5,}\b", span["text"].lower()) if w not in ignored)
    return {"people": sorted(people), "topics": [word for word, _ in sorted(tokens.items(), key=lambda x: (-x[1], x[0]))[:6]]}

