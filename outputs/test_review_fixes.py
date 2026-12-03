"""Focused regression tests using an isolated synthetic store."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from fastapi.testclient import TestClient

from dashboard import create_app as dashboard_app
from fake_device import DEVICE, TEST_KEY, Device, segment
from intake import create_app as intake_app
from moments import load_rules, select_moments
from protocol import ENDPOINT
from storage import Store
from transcription_wer import score, words
from worker import next_job


class ReviewChecks(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root)

    def test_early_auth_rejection_does_not_read_body(self):
        app = intake_app(self.root, {DEVICE: TEST_KEY})

        async def request(headers):
            async def unread():
                self.fail("The intake tried to read a rejected request body")

            async def send(message):
                if message["type"] == "http.response.start":
                    self.assertEqual(message["status"], 401)

            await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                       "scheme": "https", "path": ENDPOINT, "raw_path": ENDPOINT.encode(), "root_path": "",
                       "query_string": b"", "headers": headers, "client": ("127.0.0.1", 1234),
                       "server": ("127.0.0.1", 8765)}, unread, send)

        asyncio.run(request([]))
        asyncio.run(request([(b"x-wearable-device", b"unknown"), (b"x-wearable-signature", b"0" * 64)]))

    def test_signed_header_must_match_metadata(self):
        app = intake_app(self.root, {DEVICE: TEST_KEY, "another": TEST_KEY})
        body, headers = Device("http://127.0.0.1", TEST_KEY).multipart(*segment("synthetic", complete=False))
        headers["X-Wearable-Device"] = "another"
        with TestClient(app, base_url="https://127.0.0.1") as client:
            response = client.post(ENDPOINT, content=body, headers=headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "DEVICE_MISMATCH")

    def test_wait_for_drained_queue(self):
        with self.store.connect() as db:
            now = time.time() - 1
            db.execute("INSERT INTO recordings(device_id,recording_id,revision,changed_at) VALUES(?,?,?,?)",
                       (DEVICE, "synthetic", 1, now))
            db.execute("""INSERT INTO segments(device_id,recording_id,segment_seq,receipt_id,
                       pcm_digest,metadata_digest,pcm_bytes,complete,ingested_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                       (DEVICE, "synthetic", 0, "fixture", "x", "y", 32000, 1, now))
            db.execute("INSERT INTO device_status VALUES(?,?,?,?)", (DEVICE, 1, time.time(), '{"queue_count":2}'))
            self.assertEqual(db.execute("PRAGMA secure_delete").fetchone()[0], 1)
        self.assertIsNone(next_job(self.store, 0, True, 120))
        with self.store.connect() as db:
            db.execute("UPDATE device_status SET payload=? WHERE device_id=?", ('{"queue_count":0}', DEVICE))
        self.assertEqual(next_job(self.store, 0, True, 120)[0]["recording_id"], "synthetic")

    def test_moments_keep_and_dismiss_survive_a_new_dashboard(self):
        passages = [{"start_s": 0, "end_s": 2, "text": "Please remember to bring the test cable."},
                    {"start_s": 3, "end_s": 4, "text": "This sentence has no rule."}]
        entries = select_moments(passages, load_rules())
        self.assertEqual(len(entries), 1)
        artifact = self.root / "processed" / "test.json"
        artifact.parent.mkdir(exist_ok=True)
        artifact.write_text(json.dumps({"moments": entries}), encoding="utf-8")
        with self.store.connect() as db:
            db.execute("""INSERT INTO recordings(device_id,recording_id,revision,changed_at,done_revision,result_path)
                       VALUES(?,?,?,?,?,?)""", (DEVICE, "synthetic", 1, time.time(), 1, "processed/test.json"))
        origin = "http://127.0.0.1:8766"
        headers = {"Origin": origin, "X-Wearable-Dashboard": "1"}
        inbox = f"/api/moments/{DEVICE}"
        action = f"/api/recordings/{DEVICE}/synthetic/moments/{entries[0]['id']}"
        with TestClient(dashboard_app(self.root), base_url=origin) as client:
            self.assertEqual(len(client.get(inbox).json()["items"]), 1)
            self.assertEqual(client.put(action, json={"state": "kept"}, headers=headers).status_code, 200)
        with TestClient(dashboard_app(self.root), base_url=origin) as client:
            self.assertEqual(client.get(inbox).json()["items"], [])
            self.assertEqual(len(client.get(inbox + "?state=kept").json()["items"]), 1)
            self.assertEqual(client.put(action, json={"state": "dismissed"}, headers=headers).status_code, 200)
            self.assertEqual(len(client.get(inbox + "?state=dismissed").json()["items"]), 1)

    def test_wer(self):
        report = score(words("Bring a cable and a red case to the office."),
                       words("Bring the cable and a case to the office today."))
        self.assertAlmostEqual(report["wer"], 3 / 10)
        self.assertEqual((report["substitutions"], report["deletions"], report["insertions"]), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
