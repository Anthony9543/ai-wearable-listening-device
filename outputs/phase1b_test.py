"""Synthetic TLS integration test and optional screenshot fixture."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import http.client
import json
from pathlib import Path
import ssl
import subprocess
import sys
import time

from device_control import STATUS, SETTINGS
from fake_device import Device, TEST_KEY, changed, expect, free_port, run_worker, segment, serve, wait_ready
from protocol import RATE, control_signature
from storage import stable_id, Store
from dashboard_review import retention

DEVICE = "xiao-demo"
HERE = Path(__file__).resolve().parent


def dashboard_request(port, method, path, body=None, *, origin=True, headers=None, binary=False):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    all_headers = {"X-Wearable-Dashboard": "1", **(headers or {})}
    if origin:
        all_headers["Origin"] = f"http://127.0.0.1:{port}"
    if body is not None:
        all_headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, json.dumps(body) if body is not None else None, all_headers)
        reply = connection.getresponse()
        raw = reply.read()
        return reply.status, raw if binary else json.loads(raw)
    finally:
        connection.close()


@contextmanager
def dashboard(root, port):
    with (root / "dashboard.log").open("w") as log:
        process = subprocess.Popen(
            [sys.executable, str(HERE / "dashboard.py"), "--data-dir", str(root / "data"), "--port", str(port)],
            stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            until = time.monotonic() + 10
            while time.monotonic() < until:
                if process.poll() is not None:
                    raise RuntimeError("Dashboard exited")
                try:
                    expect(dashboard_request(port, "GET", "/api/overview?page=1"), 200)
                    break
                except OSError:
                    time.sleep(.15)
            else:
                raise TimeoutError("Dashboard startup timed out")
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)


def signed_control(client, path, fields, *, sign=True, signed_path=None):
    raw = json.dumps(fields, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    if sign:
        headers["X-Wearable-Signature"] = control_signature(TEST_KEY, signed_path or path, raw)
    return client.request("POST", path, raw, headers)


def status(revision, **more):
    return {
        "device_id": DEVICE, "boot_id": "bench-031", "sent_at_ms": int(time.time()*1000),
        "firmware_version": "1.1.0", "battery_adc_mv": 1933, "battery_mv": 3866,
        "battery_pct": 58, "docked": True, "charging": None, "sd_free_bytes": 24 * 2**30,
        "queue_count": 3, "recording_enabled": True, "recording_active": False, "rssi_dbm": -54,
        "applied_revision": revision, "last_error": None, **more,
    }


def edit_settings(port, expected, seconds):
    return dashboard_request(port, "PUT", f"/api/devices/{DEVICE}/settings", {
        "expected_revision": expected, "segment_seconds": seconds, "recording_enabled": True,
        "tx_quarter_dbm": 44, "led_brightness": 70, "voice_sensitivity": 45,
    })


def rec(name, seconds, revision=None, *, complete=False, age=0, seq=0):
    raw = b"\x00\x00" * RATE * seconds
    pcm, metadata = segment(name, seq, complete=complete, device=DEVICE, speech=raw)
    at = datetime.now().astimezone() - timedelta(seconds=age)
    fields = {"start_time": at.isoformat(timespec="seconds"),
              "bookmarks": [RATE * s for s in (12, 42, 102) if s < seconds]}
    if revision is not None:
        fields["settings_revision"] = revision
    return pcm, changed(metadata, **fields)


def scenario(root, client, port, model_dir):
    data = root / "data"
    get = lambda: expect(dashboard_request(port, "GET", "/api/overview?page=1"), 200)
    expect(dashboard_request(port, "POST", "/api/worker", {"paused": True}, origin=False), 403)
    expect(dashboard_request(port, "GET", "/api/overview?page=1", headers={"Host": "unrelated.test"}), 403)
    snapshot = {"items": [{"id":"demo-only","title":"Synthetic pending review","state":"pending"}]}
    expect(dashboard_request(port,"POST","/api/hermes/pending",snapshot,
                             headers={"X-Wearable-Hermes":"1"}),403)
    expect(dashboard_request(port,"POST","/api/hermes/pending",snapshot,origin=False,
                             headers={"Origin":"http://127.0.0.1:9123","X-Wearable-Hermes":"1"}),200)
    assert get()["pending_items"] == snapshot["items"]
    observed = status(0, charge_state="charging", charging=True, under_charge=True, undocked_battery_mv=3820,
                      undocked_battery_at_ms=int(time.time()*1000)-60000, applied_config={
        "recording_enabled": True, "tx_quarter_dbm": 34, "segment_seconds": 300,
        "led_brightness": 100, "voice_sensitivity": 50,
    })
    expect(signed_control(client, STATUS, observed, sign=False), 401, "INVALID_SIGNATURE")
    expect(signed_control(client, STATUS, observed, signed_path=SETTINGS), 401, "INVALID_SIGNATURE")
    expect(signed_control(client, STATUS, {**observed, "sent_at_ms": observed["sent_at_ms"]-300000}),
           401, "STALE_CONTROL")
    expect(signed_control(client, STATUS, observed), 200)
    seen = get()["devices"][0]["seen_at"]
    expect(signed_control(client, STATUS, observed), 200)
    assert get()["devices"][0]["seen_at"] == seen
    assert get()["devices"][0]["status"]["battery_adc_mv"] == 1933
    assert get()["devices"][0]["status"]["charge_state"] == "charging"
    assert get()["devices"][0]["status"]["undocked_battery_mv"] == 3820
    assert get()["devices"][0]["applied"]["tx_quarter_dbm"] == 34
    desired = expect(edit_settings(port, 0, 15), 200)
    assert desired["revision"] == 1 and get()["devices"][0]["applied"]["revision"] == 0
    expect(edit_settings(port, 0, 30), 409, "SETTINGS_CHANGED")
    capacity_report = status(0, sd_total_bytes=32000000000, sent_at_ms=observed["sent_at_ms"]+1)
    expect(signed_control(client, STATUS, capacity_report), 200)
    assert get()["devices"][0]["status"]["sd_total_bytes"] == 32000000000
    request = {key: status(0)[key] for key in ("device_id", "boot_id", "sent_at_ms")}
    assert expect(signed_control(client, SETTINGS, request), 200) == desired
    expect(signed_control(client, STATUS, status(1, sent_at_ms=observed["sent_at_ms"]+2)), 200)
    assert get()["devices"][0]["applied"]["revision"] == 1
    print("PASS pinned status, replay, scoped HMAC, freshness, settings concurrency and applied revision", flush=True)

    adjustable = rec("Variable-segment", 15, 1, complete=True)
    expect(client.send(*adjustable), 200)
    expect(client.send(*rec("Bad-length", 16, 1, complete=True)), 422, "PCM_LENGTH_MISMATCH")
    expect(client.send(*rec("Bad-revision", 15, 95, complete=True)), 409, "UNKNOWN_SETTINGS_REVISION")
    assert expect(edit_settings(port, 1, 30), 200)["revision"] == 2
    expect(client.send(*adjustable), 200)
    for name, seconds, age in (("Morning-notes",154,1200),("Walk-and-thoughts",236,7200),("Evening-review",187,86400)):
        expect(client.send(*rec(name, seconds, age=age)), 200)
    assert get()["devices"][0]["today"] == 4
    print("PASS dynamic lengths, old revision replay and unique daily count", flush=True)

    expect(dashboard_request(port, "POST", "/api/worker", {"paused": True}), 200)
    run_worker(data)
    assert all(not row["playable"] for row in get()["recordings"])
    expect(dashboard_request(port, "POST", "/api/worker", {"paused": False}), 200)
    run_worker(data, *(("--model-dir", model_dir) if model_dir else ()))
    assert all(row["playable"] for row in get()["recordings"])
    wav = f"/api/recordings/{DEVICE}/Morning-notes/audio"
    code, raw = dashboard_request(port, "GET", wav, headers={"Range": "bytes=0-43"}, binary=True)
    assert code == 206 and raw.startswith(b"RIFF") and len(raw) == 44
    morning = next(x for x in get()["recordings"] if x["recording_id"] == "Morning-notes")
    assert morning["seconds"] == 154 and morning["bookmarks"] == [12,42,102]
    action = f"/api/recordings/{DEVICE}/Variable-segment"
    expect(dashboard_request(port, "POST", action+"/rerun"), 200)
    assert not next(x for x in get()["recordings"] if x["recording_id"] == "Variable-segment")["playable"]
    run_worker(data)
    assert list((data/"processed"/stable_id(DEVICE,"Variable-segment")).glob("*-run1.wav"))
    print("PASS worker pause/resume, stitching, bookmarks, WAV range playback and rerun", flush=True)

    expect(dashboard_request(port, "DELETE", action, {"confirm": "different"}), 400, "CONFIRM_REQUIRED")
    expect(dashboard_request(port, "DELETE", action, {"confirm": "Variable-segment"}), 200)
    assert not (data/"segments"/(stable_id(DEVICE,"Variable-segment",0)+".pcm")).exists()
    assert not (data/"processed"/stable_id(DEVICE,"Variable-segment")).exists()
    pending_pcm, pending_json = root / "delete-test.pcm", root / "delete-test.json"
    pending_pcm.write_bytes(adjustable[0])
    pending_json.write_bytes(adjustable[1])
    deleted = expect(client.send(pending_pcm.read_bytes(), pending_json.read_bytes()), 410, "RECORDING_DELETED")
    metadata = json.loads(pending_json.read_bytes())
    assert deleted["status"] == "deleted"
    assert all(deleted[k] == metadata[k] for k in ("device_id","recording_id","segment_seq","sha256"))
    pending_json.rename(pending_json.with_suffix(".acked"))
    pending_pcm.unlink()
    pending_json.with_suffix(".acked").unlink()
    assert not pending_pcm.exists() and not pending_json.exists()
    assert all(x["recording_id"]!="Variable-segment" for x in get()["recordings"])
    print("PASS confirmed file purge and deletion tombstone", flush=True)

    expect(client.send(*rec("Quick-bookmark", 84, age=300, seq=1)), 200)
    expect(signed_control(client, STATUS, status(1, last_error="UPLOAD_RECEIPT_MISSING")), 200)
    expect(dashboard_request(port, "POST", "/api/worker", {"paused": True}), 200)
    assert get()["worker"]["state"] == "paused"
    print("PASS populated dashboard fixture with pending settings, queued audio and failure codes", flush=True)

    review_path = f"/api/recordings/{DEVICE}/Morning-notes"
    store = Store(data)
    with store.connect() as db:
        path = data / db.execute("SELECT result_path FROM recordings WHERE recording_id='Morning-notes'").fetchone()[0]
    artifact = json.loads(path.read_text())
    artifact["utterances"] = [{"start_s":12,"end_s":14,"text":"Synthetic checkpoint alpha"}]
    if not model_dir:
        with store.connect() as db:
            db.execute("UPDATE recordings SET result_engine='faster-whisper' WHERE recording_id='Morning-notes'")
    path.write_text(json.dumps(artifact),encoding="utf-8")
    expect(dashboard_request(port,"PUT",review_path+"/annotation",{"tag":"Class","speakers":{"Speaker 1":"Anthony"}}),200)
    found = expect(dashboard_request(port,"GET",f"/api/search/{DEVICE}?q=checkpoint"),200)["matches"]
    assert found[0]["speaker"] == "Anthony" and found[0]["start_s"] == 12
    with store.connect() as db:
        db.execute("UPDATE recordings SET changed_at=? WHERE recording_id='Morning-notes'",(time.time()-172800,))
    expect(dashboard_request(port,"PUT","/api/retention",{"retention_days":1}),200)
    retention(store, lambda *_: None)
    expect(dashboard_request(port,"GET",review_path+"/audio"),410,"AUDIO_PRUNED")
    assert expect(dashboard_request(port,"GET",review_path+"/transcript"),200)["spans"][0]["text"]
    expect(dashboard_request(port,"POST",f"/api/privacy/{DEVICE}",{"minutes":10,"confirm":False}),400)
    expect(dashboard_request(port,"POST",f"/api/privacy/{DEVICE}",{"minutes":10,"confirm":True}),200)
    late, raw = rec("Delayed-private",15,age=180)
    reply = expect(client.send(late, changed(raw,battery_mv=3820,dropped_samples=12)),410,"RECORDING_DELETED")
    assert reply["status"] == "deleted"
    print("PASS transcript search, labels, retention, confirmed privacy window and late device deletion receipt",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="New fixture directory")
    parser.add_argument("--certificate", required=True, type=Path)
    parser.add_argument("--tls-key", required=True, type=Path)
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True)
    config = root / "test-keys.json"
    config.write_text(json.dumps({DEVICE: TEST_KEY.hex()}), encoding="utf-8")
    certificate = args.certificate.resolve()
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate.read_text())).hexdigest()
    intake_port, dashboard_port = free_port(), free_port()
    client = Device(f"https://127.0.0.1:{intake_port}", TEST_KEY, certificate, pin)
    with serve(root, intake_port, ("--tls-cert", str(certificate), "--tls-key", str(args.tls_key.resolve()),
                                  "--hmac", "--hmac-keys", str(config))) as process, dashboard(root, dashboard_port):
        wait_ready(client, process)
        scenario(root, client, dashboard_port, args.model_dir)

