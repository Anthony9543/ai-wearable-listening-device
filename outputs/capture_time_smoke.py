"""Synthetic capture-clock and incomplete recording regressions."""
from contextlib import closing
from unittest.mock import patch
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import shutil
import tempfile
import time
from fastapi.testclient import TestClient
from capture_time import recorded_order
from dashboard import create_app as dashboard_app
from fake_device import TEST_KEY, changed, segment
from intake import create_app
from phase1b_test import DEVICE
from protocol import parse_metadata
from review_inbox_smoke import report
from storage import Store
from worker import next_job, process


def check(root):
    store = Store(root)
    now = int(time.time()*1000)
    def add(boot, number, seq=0, seal=None, synced=None, boot_ms=None):
        bid = f"001122334455-{boot:016x}"
        rid = f"mic-{bid}-{number:020d}"
        pcm, raw = segment(rid, seq, device=DEVICE, speech=bytes(3200))
        raw = changed(raw, boot_id=bid, boot_ms=number*60000 + seq*100 if boot_ms is None else boot_ms,
                      recording_end_seq=seal, start_time=synced,
                      time_confidence="synced" if synced else "uncertain")
        store.put(parse_metadata(raw), raw, pcm)
        return bid, rid

    with TestClient(create_app(root,{DEVICE:TEST_KEY}),base_url="https://testserver") as client:
        later, newest = add(18,1)
        _, unknown = add(17,1)
        _, second = add(16,2)
        early, first = add(16,1)
        assert report(client, now-2, boot_id=early, boot_ms=600000, queue_count=0).status_code == 200
        assert report(client, now-1, boot_id=later, boot_ms=180000, queue_count=0).status_code == 200
        assert report(client, now, boot_id=early, boot_ms=610000, queue_count=0).status_code == 200
    with store.connect() as db:
        captured = db.execute("SELECT recorded_start_wall,time_source FROM segments WHERE recording_id=?",(first,)).fetchone()
        assert tuple(captured) == ((now-2-600000+60000)/1000,"backdated")
        assert db.execute("SELECT rejected_offset_ms FROM boot_clock WHERE boot_id=?",(early,)).fetchone()[0] is not None
        assert db.execute("SELECT recorded_start_wall FROM segments WHERE recording_id=?",(unknown,)).fetchone()[0] is None
    with TestClient(dashboard_app(root),base_url="http://127.0.0.1:8766") as dash:
        with patch("dashboard.recorded_order", wraps=recorded_order) as sort:
            rows = dash.get("/api/overview?page=1").json()["recordings"]
            assert dash.get("/api/overview?page=1").json()["recordings"] == rows
            assert sort.call_count == 1
        assert [r["recording_id"] for r in rows]==[newest,unknown,second,first],rows
        assert rows[1]["time_uncertain"]

    independent = datetime.now(timezone.utc)
    _, synced_before_collision = add(16,3,synced=independent.isoformat())
    with store.connect() as db:
        assert db.execute("SELECT time_source FROM segments WHERE recording_id=?",
                          (synced_before_collision,)).fetchone()[0] == "backdated"
    with TestClient(create_app(root,{DEVICE:TEST_KEY}),base_url="https://testserver") as client:
        assert report(client,now+1,boot_id=early,boot_ms=20,queue_count=0).status_code==200
    _, collided = add(16,4,synced=datetime.now(timezone.utc).isoformat())
    with store.connect() as db:
        assert db.execute("SELECT collision FROM boot_observations WHERE boot_id=?",(early,)).fetchone()[0]
        assert tuple(db.execute("SELECT recorded_start_wall,time_source FROM segments WHERE recording_id=?",
                                (collided,)).fetchone())[1] == "synced"
        assert tuple(db.execute("SELECT recorded_start_wall,time_source FROM segments WHERE recording_id=?",
                                (first,)).fetchone()) == (None,"approximate")
        assert tuple(db.execute("SELECT recorded_start_wall,time_source FROM segments WHERE recording_id=?",
                                (synced_before_collision,)).fetchone()) == (independent.timestamp(),"synced")
    for seq in (4,0,3,1):
        _, sealed = add(19,1,seq,4)
    with store.connect() as db:
        db.execute("UPDATE recordings SET done_revision=revision WHERE recording_id<>?",(sealed,))
        db.execute("UPDATE recordings SET changed_at=? WHERE recording_id=?",(time.time()-180,sealed))
    job, segments = next_job(store,0,False,120)
    assert job["recording_id"]==sealed
    process(store,job,segments,None)
    with store.connect() as db:
        artifact = db.execute("SELECT result_path FROM recordings WHERE recording_id=?",(sealed,)).fetchone()[0]
        payload = json.loads((root/artifact).read_text())
        assert payload["partial"] and payload["gaps"][0]["first_missing_seq"]==2
    add(19,1,2,4)
    job, segments = next_job(store,0,False,120)
    assert job["revision"]==5
    process(store,job,segments,None)
    with store.connect() as db:
        artifact = db.execute("SELECT result_path FROM recordings WHERE recording_id=?",(sealed,)).fetchone()[0]
        assert not json.loads((root/artifact).read_text())["partial"]

    out_of_order, _ = add(20,2)
    add(20,1)
    with store.connect() as db:
        assert not db.execute("SELECT collision FROM boot_observations WHERE boot_id=?",(out_of_order,)).fetchone()
    add(20,3,boot_ms=100)
    with store.connect() as db:
        assert db.execute("SELECT collision FROM boot_observations WHERE boot_id=?",(out_of_order,)).fetchone()[0]
    migration = root/"migration"
    migration.mkdir()
    shutil.copytree(root/"segments",migration/"segments")
    with closing(sqlite3.connect(store.db)) as live, closing(sqlite3.connect(migration/"intake.sqlite3")) as copied:
        live.backup(copied)
        copied.execute("DROP INDEX segments_boot_order")
        copied.execute("ALTER TABLE segments DROP COLUMN recorded_start_wall")
        copied.execute("ALTER TABLE segments DROP COLUMN synced_wall")
        copied.execute("DROP TABLE segment_speech_preview")
        copied.execute("DROP TABLE analysis_cache_control")
        copied.execute("DELETE FROM boot_clock")
        copied.execute("DELETE FROM boot_observations")
        copied.commit()
    with TestClient(dashboard_app(migration),base_url="http://127.0.0.1:8766") as dash:
        assert dash.get("/api/overview?page=1").status_code == 200
    migrated = Store(migration)
    with migrated.connect() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert db.execute("SELECT count(*) FROM segments").fetchone()[0]==14
        assert db.execute("SELECT count(*) FROM segments WHERE recorded_start_wall IS NOT NULL").fetchone()[0]>=1

    synced_time = datetime.fromtimestamp((now-99000)/1000, timezone.utc)
    clock_boot, clock_record = add(25, 1, synced=synced_time.isoformat())
    with TestClient(create_app(root,{DEVICE:TEST_KEY}),base_url="https://testserver") as client:
        assert report(client, now+5000, boot_id=clock_boot, boot_ms=165000).status_code==200
    with store.connect() as db:
        assert tuple(db.execute("SELECT recorded_start_wall,time_source FROM segments WHERE recording_id=?",
                                (clock_record,)).fetchone()) == (synced_time.timestamp(),"synced")

    print("PASS capture backdating, undated boot placement, skew/collision guards, late chunk reprocessing, migration and synced timestamp stability")

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="wearable-clock-") as directory:
        check(Path(directory))
