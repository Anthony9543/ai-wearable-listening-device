"""Synthetic signed dock and inbox acceptance test, optionally with real local Qwen."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import time
import wave

from fastapi.testclient import TestClient

from after_dock import generate_window, run_pass
from dashboard import create_app
from device_control import STATUS
from fake_device import TEST_KEY, changed, segment
from intake import create_app as intake_app
from phase1b_test import DEVICE, status
from protocol import RATE, control_signature, parse_metadata
from review_inbox import MergeReview, inbox_db, model_batches
from storage import Store, stable_id


def report(client, sent, *, signed=True, **fields):
    raw = json.dumps(status(0, sent_at_ms=sent, **fields)).encode()
    headers = {"X-Wearable-Signature": control_signature(TEST_KEY, STATUS, raw)} if signed else {}
    return client.post(STATUS, content=raw, headers=headers)


def recording(store, name, at, speaker, text, *, revise=False):
    complete = name == "lecture" and not revise
    seconds = 300 if complete else 20
    pcm, raw = segment(name, seq=int(revise), device=DEVICE, complete=complete, speech=bytes(RATE * 2 * seconds))
    raw = changed(raw, start_time=(at + timedelta(seconds=300 * int(revise))).isoformat())
    store.put(parse_metadata(raw), raw, pcm)
    directory = store.root / "processed" / stable_id(DEVICE, name)
    directory.mkdir(parents=True, exist_ok=True)
    artifact = directory / f"transcript-{1 + int(revise)}.json"
    artifact.write_text(json.dumps({"wav_file": "audio.wav", "utterances": [
        {"speaker": speaker, "start_s": 1, "end_s": 8, "text": text},
    ]}), encoding="utf-8")
    with wave.open(str(directory / "audio.wav"), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes((bytes(RATE * 2 * 300) if revise else b"") + pcm)
    with store.connect() as db:
        db.execute("""UPDATE recordings SET done_revision=revision,result_engine='faster-whisper',result_path=?
                      WHERE device_id=? AND recording_id=?""",
                   (str(artifact.relative_to(store.root)), DEVICE, name))


def extract(spans, model):
    span = spans[0]
    proposals = {
        "lecture": ("assignment", "Compare two sources", "Plan an 800-word essay comparing two sources. Include citations."),
        "commitment": ("email", "Email Maya the outline", "Draft an email to Maya with the plan for the comparison essay."),
    }
    kind, title, detail = proposals[span["recording"]]
    return {"summary": title, "proposals": [{
        "kind": kind, "title": title, "detail": detail, "sources": spans,
        "action": kind, "topic": "comparison essay",
        "uncertainty": "Confirm the sources and submission date.",
    }]}


def fixed_completion(model, prompt, batch):
    return MergeReview(links=[(batch[0]["id"], batch[1]["id"])])


def check(root, model, *, preview=False):
    store = Store(root)
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    before = midnight - timedelta(hours=2)
    after = midnight + timedelta(hours=2)
    opening = {"dock_id": "bench-031-1", "dock_started_ms": int(before.timestamp() * 1000)}
    closing = {"dock_id": "bench-031-2", "dock_started_ms": int(after.timestamp() * 1000)}
    stamp = int(time.time() * 1000) - 100
    with TestClient(intake_app(root, {DEVICE: TEST_KEY}), base_url="https://testserver") as intake:
        assert report(intake, stamp, signed=False, **opening).status_code == 401
        assert report(intake, stamp, **opening).status_code == 200
        assert report(intake, stamp, **opening).status_code == 200
        assert report(intake, stamp + 1, **opening).status_code == 200
        assert report(intake, stamp + 2, **closing).status_code == 200
        assert report(intake, stamp + 3, **closing).status_code == 200
        invalid = {**closing, "dock_started_ms": closing["dock_started_ms"] + 1}
        assert report(intake, stamp + 4, **invalid).status_code == 409
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM dock_boundaries").fetchone()[0] == 2
    lecture_time, commitment_time = midnight - timedelta(hours=1), midnight + timedelta(hours=1)
    lecture = "Write an 800-word essay comparing two sources on the same event and include citations."
    commitment = "I’ll email Maya my outline for the comparison essay from class."
    recording(store, "lecture", lecture_time, "Teacher", lecture)
    recording(store, "commitment", commitment_time, "Anthony", commitment)
    calls = []

    def complete(*args):
        calls.append(1)
        try:
            return (generate_window if model else fixed_completion)(*args)
        except ValueError as error:
            print(f"Synthetic completion failed: {error}", flush=True)
            raise

    run_pass(root, model or "synthetic", 0, extract, complete)
    assert len(calls) == 1
    with inbox_db(root) as db:
        assert db.execute("SELECT COUNT(*) FROM review_windows WHERE rebuilt_at IS NOT NULL").fetchone()[0] == 1
    run_pass(root, model or "synthetic", 0, extract, complete)
    assert len(calls) == 1, "Unchanged window ran the model again"
    origin = "http://127.0.0.1:8766"
    headers = {"Origin": origin, "X-Wearable-Dashboard": "1"}
    inbox = f"/api/inbox/{DEVICE}"
    with TestClient(create_app(root), base_url=origin) as dashboard:
        result = dashboard.get(inbox).json()
        assert len(result["windows"]) == 1
        window = result["windows"][0]
        assert window["kind"] == "dock" and window["start"] == before.timestamp() and window["end"] == after.timestamp()
        assert window["batches"] == 1 and window["input_bytes"] > 0
        joined = {item["kind"]: item for item in result["items"]}
        assert {"assignment", "email"} <= joined.keys()
        for kind in ("assignment", "email"):
            evidence = joined[kind]["sources"]
            assert {span["recording"] for span in evidence} == {"lecture", "commitment"}, f"{kind} failed to join"
            assert all(span["device"] == DEVICE and span["segments"][0]["segment"] == 0
                       and span["start_s"] < span["end_s"] and span["playable"] for span in evidence)
            audio = f"/api/recordings/{DEVICE}/{evidence[0]['recording']}/audio"
            assert dashboard.get(audio, headers={"Range": "bytes=0-15"}).status_code == 206
        print(f"Dock rebuild: {window['input_bytes']} input bytes, {window['batches']} batch, "
              f"{window['model_seconds']:.2f} seconds in completion calls")
        if model or preview:
            return
        window_id = window["id"]
        email, assignment = joined["email"], joined["assignment"]
        email_path = f"{inbox}/{window_id}/{email['id']}"
        assert dashboard.put(email_path, json={"action": "keep", "version": email["version"]}).status_code == 403
        assert dashboard.put(email_path, headers=headers, json={
            "action": "edit", "version": email["version"], "text": "Edited outline draft for Maya.",
        }).status_code == 200
        assert dashboard.put(email_path, headers=headers, json={
            "action": "keep", "version": email["version"],
        }).status_code == 409
        assert dashboard.put(f"{inbox}/{window_id}/{assignment['id']}", headers=headers, json={
            "action": "dismiss", "version": assignment["version"],
        }).status_code == 200
        recording(store, "lecture", lecture_time, "Teacher", lecture + " Use primary sources.", revise=True)
        assert not dashboard.get(inbox).json()["items"], "Stale evidence still visible"
        run_pass(root, "synthetic", 0, extract, complete)
        rebuilt = {item["kind"]: item for item in dashboard.get(inbox).json()["items"]}
        assert rebuilt["email"]["id"] == email["id"] and rebuilt["email"]["state"] == "kept"
        assert rebuilt["email"]["edited_text"] == "Edited outline draft for Maya." and rebuilt["email"]["evidence_changed"]
        assert rebuilt["assignment"]["state"] == "dismissed" and rebuilt["assignment"]["evidence_changed"]
        manual = {"start": before.timestamp() + 1, "end": after.timestamp() - 1}
        queued = dashboard.post(inbox + "/ranges", headers=headers, json=manual)
        assert queued.status_code == 202
        manual_id = queued.json()["window"]
        assert dashboard.post(inbox + "/ranges", headers=headers, json=manual).json()["window"] == manual_id
        run_pass(root, "synthetic", 0, extract, complete)
        assert len(dashboard.get(inbox, params={"window": manual_id}).json()["items"]) == 2
        assert dashboard.request("DELETE", f"/api/recordings/{DEVICE}/commitment", headers=headers,
                                 json={"confirm": "commitment"}).status_code == 200
        assert not dashboard.get(inbox).json()["items"]
        with inbox_db(root) as db:
            assert db.execute("SELECT COUNT(*) FROM inbox_items WHERE edited_text IS NOT NULL").fetchone()[0] == 0
        candidate = {"kind": "assignment", "title": "Plan", "detail": "wide " * 600,
                     "sources": [{"recording": "demo", "speaker": "Teacher", "text": "quote " * 200}]}
        batches = list(model_batches([candidate] * 25))
        assert len(batches) > 1 and all(size <= 16000 for _, size in batches)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Run the join using the named model in loopback LM Studio")
    parser.add_argument("--fixture", type=Path, help="Keep a fresh synthetic fixture for screenshots")
    args = parser.parse_args()
    if args.fixture:
        args.fixture.mkdir(parents=True, exist_ok=False)
        check(args.fixture, args.model, preview=True)
    else:
        with tempfile.TemporaryDirectory() as directory:
            check(Path(directory), args.model)
    print("PASS: two recordings joined across midnight using two signed dock boundaries")
