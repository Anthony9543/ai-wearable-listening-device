"""Synthetic battery status and estimate smoke."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from fastapi.testclient import TestClient

from battery import estimate
from dashboard import create_app as dashboard_app
from fake_device import TEST_KEY
from intake import create_app
from phase1b_test import DEVICE
from review_inbox_smoke import report
from storage import Store


def run(root):
    now = int(time.time()*1000)
    boot = "synthetic-voltage-boot"
    rows = [dict(boot_id=boot, uptime_ms=i*60000, mv=4000-i*3,
                 activity="recording", docked=False) for i in range(61)]
    with TestClient(create_app(root, {DEVICE: TEST_KEY}), base_url="https://testserver") as client:
        assert client.get("/v1/time").json()["battery_status"] == 1
        assert report(client, now-1, boot_id=boot, boot_ms=3600000).status_code == 200
        for i in range(0, len(rows), 12):
            fields = dict(boot_id=boot, boot_ms=3600000+i, battery_sense="connected",
                          battery_samples=rows[i:i+12])
            assert report(client, now+i, **fields).status_code == 200
            assert report(client, now+i, **fields).status_code == 200
        assert report(client, now+70, boot_id=boot, battery_samples=[{**rows[0], "mv":2999}]).status_code == 422
        assert report(client, now+71, boot_id=boot, battery_samples=rows[:13]).status_code == 422
        missing = dict(boot_id=boot, uptime_ms=3660000, wall_ms=now+60000,
                       activity="wifi_connecting", docked=True, rssi=-65, mv=None)
        assert report(client, now+72, boot_id=boot, battery_sense="not_connected",
                      battery_samples=[missing]).status_code == 200
    with Store(root).connect() as db:
        assert db.execute("SELECT count(*) FROM battery_samples").fetchone()[0] == 62
        assert db.execute("SELECT count(*) FROM segments").fetchone()[0] == 0
    assert estimate(rows) == {"percent":49,"drain_per_hour":33.0,"hours_remaining":1.5}
    assert estimate(rows[:20])["hours_remaining"] is None
    assert estimate([*rows, missing])["percent"] is None
    timestamps = (now-3600100, now, now+60000)
    days = {datetime.fromtimestamp(ms/1000).date() for ms in timestamps}
    with TestClient(dashboard_app(root), base_url="http://127.0.0.1:8766") as client:
        samples = []
        for day in sorted(days):
            r = client.get(f"/api/day/{DEVICE}", params={"day":str(day)})
            r.raise_for_status()
            samples.extend(r.json()["battery_monitor"]["samples"])
        assert len(samples) == 62 and samples[-1]["mv"] is None and samples[-1]["rssi"] == -65
        assert client.get("/api/status", params={"device":DEVICE}).json()["device"]["battery_sense"] == "not_connected"


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        run(Path(tmp))
    print("PASS signed battery batches, replay, legacy status, day assignment, missing sense and estimates")
