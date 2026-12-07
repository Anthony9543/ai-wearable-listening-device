"""Disposable signed HTTPS drain benchmark using offline synthetic speech."""
import argparse
from contextlib import closing, contextmanager
import hashlib
from itertools import chain
import json
from pathlib import Path
from datetime import datetime, timezone
import sqlite3
import subprocess
import sys
import tempfile
import time

from fake_device import Device, PinnedConnection, TEST_KEY, changed, expect, free_port, segment, wait_ready
from ima_adpcm import BLOCK
from protocol import ENDPOINT, RATE, sha256
from storage import Store
from worker import next_job
from dashboard import create_app as dashboard_app
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
DEVICE = "fake-xiao"


def silence(samples):
    whole, tail = divmod(samples, 320)
    return ((BLOCK.pack(0, 0, 0, 320) + bytes(160)) * whole +
            (BLOCK.pack(0, 0, 0, tail) + bytes(tail // 2) if tail else b""))


def cases(count, quiet, voice):
    started = int(time.time()) - count * 60
    groups = [min(10, count - first) for first in range(0, count, 10)]
    for group in [*reversed(range(0,len(groups),2)), *range(1,len(groups),2)]:
        total = groups[group]
        for seq in range(total):
            speech = group % 2 == 0 and seq == min(1,total-1)
            audio = voice if speech else quiet
            _, sidecar = segment(f"mic-synthetic-{group}", seq, device=DEVICE, speech=audio)
            captured = datetime.fromtimestamp(started+(group*10+seq)*60,timezone.utc).isoformat()
            yield audio, changed(sidecar, start_time=captured, segment_seconds=60, recording_end_seq=total-1,
                                 codec="ima_adpcm", speech_score=55 if speech else 0, sha256=sha256(audio))


def stop_fixture_process(process):
    if process.poll() is None:
        # Windows venv executables can have a child interpreter.
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=12)


@contextmanager
def serve_fixture(root, port, extra):
    with (root / "server.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen([
            sys.executable, "-B", str(HERE / "intake.py"), "--port", str(port),
            "--data-dir", str(root / "data"), *extra,
        ], stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            yield process
        finally:
            stop_fixture_process(process)
    # The Windows file handles for the child interpreter can close just after its launcher exits.
    time.sleep(.5)


def run(root, certificate, key_path, count, quiet, voice, model, mode, pace=0):
    data = root / "data"
    keys = root / "synthetic-keys.json"
    keys.write_text(json.dumps({DEVICE: TEST_KEY.hex()}), encoding="utf-8")
    pin = hashlib.sha256(__import__("ssl").PEM_cert_to_DER_cert(certificate.read_text())).hexdigest()
    port = free_port()
    wire = Device(f"https://127.0.0.1:{port}", TEST_KEY, certificate, pin)
    extra = ["--tls-cert", str(certificate), "--tls-key", str(key_path), "--hmac", "--hmac-keys", str(keys)]
    with serve_fixture(root, port, extra) as intake:
        wait_ready(wire, intake)
        store = Store(data)
        data_url = (data / "intake.sqlite3").resolve().as_uri() + "?mode=ro"
        worker = None
        with (root / "worker.log").open("w", encoding="utf-8") as log:
            if model:
                worker = subprocess.Popen([
                    sys.executable, "-B", str(HERE / "worker.py"), "--data-dir", str(data), "--model-dir", str(model),
                    "--cpu-threads", "2", "--settle-seconds", "0",
                    "--no-defer-during-drain" if mode=="on" else "--defer-during-drain",
                    "--hybrid-during-drain" if mode=="hybrid" else "--no-hybrid-during-drain",
                ], stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                connection = PinnedConnection("127.0.0.1", port, certificate, pin)
                pending = cases(count, quiet, voice)
                first = next(pending)
                body, headers = wire.multipart(*first)
                connection.putrequest("POST", ENDPOINT)
                for name, value in {**headers, "Content-Length": str(len(body))}.items():
                    connection.putheader(name, value)
                connection.endheaders()
                connection.send(body[:len(body) // 2])
                connection.close()
                first_transcribed = None
                bytes_sent = 0
                source_port = None
                started = time.perf_counter()
                with closing(sqlite3.connect(data_url, uri=True)) as db, TestClient(
                        dashboard_app(data), base_url="http://127.0.0.1:8766") as dashboard:
                    def visible_words():
                        response = dashboard.get("/api/overview?page=1")
                        assert response.status_code == 200
                        return any(row.get("speech") == "words" for row in response.json()["recordings"])
                    for index, (audio, raw) in enumerate(chain((first,), pending)):
                        if pace: time.sleep(max(0,started+index*pace-time.perf_counter()))
                        body, headers = wire.multipart(audio, raw)
                        connection.request("POST", ENDPOINT, body, headers)
                        response = connection.getresponse()
                        receipt = expect((response.status, json.loads(response.read())), 200)
                        assert receipt["wire_bytes"] == len(audio) and receipt["pcm_bytes"] == 60 * RATE * 2
                        current_port = connection.sock.getsockname()[1]
                        if source_port is None:
                            source_port = current_port
                        assert current_port == source_port, "Server closed the active keep-alive connection"
                        bytes_sent += len(body)
                        if index == 0:
                            first_receipt = receipt
                            if count >= 10:
                                assert next_job(store, 0, False, 0) is None, "Out-of-order group published early"
                        if worker and first_transcribed is None and db.execute(
                            "SELECT result_path FROM recordings WHERE result_engine IN ('faster-whisper','speech-preview') AND done_revision=revision LIMIT 1"
                        ).fetchone() and visible_words():
                            first_transcribed = time.perf_counter() - started
                    drain = time.perf_counter() - started
                    body, headers = wire.multipart(*first)
                    connection.request("POST", ENDPOINT, body, headers)
                    replay = connection.getresponse()
                    assert expect((replay.status, json.loads(replay.read())), 200) == first_receipt
                    assert db.execute("SELECT COUNT(*) FROM segments").fetchone()[0] == count
                    until = time.monotonic() + 30
                    while worker and first_transcribed is None and time.monotonic() < until and worker.poll() is None:
                        if visible_words():
                            first_transcribed = time.perf_counter() - started
                        else:
                            time.sleep(.1)
                connection.close()
                if worker:
                    assert first_transcribed is not None, "Worker did not publish a synthetic transcript"
                    with TestClient(dashboard_app(data), base_url="http://127.0.0.1:8766") as dashboard:
                        response = dashboard.get("/api/overview?page=1")
                        assert response.status_code == 200
                        assert any(row.get("speech") == "words" for row in response.json()["recordings"])
                    assert first_transcribed < 300, "Dashboard speech target missed"
                else:
                    assert next_job(store, 0, False, 0) is not None, "Complete sealed recording not ready"
                print(f"PASS {count} chunks over one socket after interrupted upload; "
                      f"worker={mode}, drain={drain:.2f} s, "
                      f"receive={bytes_sent/1024/drain:.0f} KiB/s, "
                      f"first speech={first_transcribed if worker else 'n/a'}", flush=True)
            finally:
                if worker:
                    stop_fixture_process(worker)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--certificate", required=True, type=Path)
    p.add_argument("--key", required=True, type=Path)
    p.add_argument("--pcm", required=True, type=Path)
    p.add_argument("--adpcm", required=True, type=Path)
    p.add_argument("--model", required=True, type=Path)
    p.add_argument("--chunks", type=int, default=960)
    p.add_argument("--pace",type=float,default=0)
    p.add_argument("--modes",nargs="+",choices=("off","on","deferred","hybrid"),default=("off","on","deferred","hybrid"))
    args = p.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    samples = args.pcm.stat().st_size // 2
    voiced = args.adpcm.read_bytes() + silence(60 * RATE - samples)
    quiet = silence(60 * RATE)
    for mode in args.modes:
        model = None if mode=='off' else args.model
        with tempfile.TemporaryDirectory(dir=args.root, prefix="drain-140-") as directory:
            run(Path(directory), args.certificate, args.key, args.chunks, quiet, voiced, model, mode,args.pace)
