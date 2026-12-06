"""Generate synthetic segments and exercise the Phase 1 wire protocol."""
import argparse
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, time as clock_time, timedelta, timezone
import hashlib
import hmac
import http.client
import json
from pathlib import Path
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid
import wave

from protocol import ENDPOINT, FULL_BYTES, RATE, control_signature, sha256, signature
from storage import stable_id

HERE = Path(__file__).resolve().parent
DEVICE = "fake-xiao"
TEST_KEY = bytes.fromhex("28" * 32)


def segment(recording, seq=0, *, complete=True, reboot=False, device=DEVICE, speech=None):
    # Deterministic square-wave PCM with a different payload for each sequence.
    pattern = array("h", [400 + seq if tick < 40 else -400 - seq for tick in range(80)])
    if sys.byteorder != "little":
        pattern.byteswap()
    block = pattern.tobytes()
    size = FULL_BYTES if complete else RATE * 2
    pcm = speech if speech is not None else (block * (size // len(block) + 1))[:size]
    metadata = {
        "device_id": device, "recording_id": recording, "segment_seq": seq,
        "boot_id": "boot-2" if reboot else "boot-1",
        "format": {"sample_rate": RATE, "bits": 16, "channels": 1},
        "start_time": None if reboot else datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "time_confidence": "uncertain" if reboot else "synced",
        "monotonic_sample_offset": 0 if reboot else seq * RATE * 300,
        "bookmarks": [0, 1000], "sha256": sha256(pcm), "complete": complete,
    }
    return pcm, encode(metadata)


def encode(metadata):
    return json.dumps(metadata, separators=(",", ":")).encode("utf-8")


def changed(sidecar, **fields):
    return encode({**json.loads(sidecar), **fields})


class PinnedConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, certificate, pin):
        super().__init__(host, port, timeout=10, context=ssl.create_default_context(cafile=str(certificate)))
        self.pin = pin

    def connect(self):
        super().connect()
        actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual, self.pin):
            self.close()
            raise ssl.SSLError("Unexpected server certificate fingerprint")


class Device:
    def __init__(self, url, key=None, certificate=None, pin=None):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/"):
            raise ValueError("Use the server origin, for example http://127.0.0.1:8765")
        if parsed.scheme == "https" and (certificate is None or not pin):
            raise ValueError("HTTPS requires --certificate and --pin-sha256")
        self.origin = parsed
        self.key = key
        self.certificate = certificate
        self.pin = pin

    def request(self, method, path, body=None, headers=None):
        host, port = self.origin.hostname, self.origin.port
        if self.origin.scheme == "https":
            connection = PinnedConnection(host, port, self.certificate, self.pin)
        else:
            connection = http.client.HTTPConnection(host, port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def multipart(self, pcm, sidecar, signed=None):
        boundary = uuid.uuid4().hex
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        headers["X-Wearable-Device"] = json.loads(sidecar)["device_id"]
        if signed is None and self.key is not None:
            signed = signature(self.key, sidecar, json.loads(sidecar)["sha256"])
        if signed is not None:
            headers["X-Wearable-Signature"] = signed
        body = b"\r\n".join([
            f"--{boundary}".encode(),
            b'Content-Disposition: form-data; name="metadata"; filename="segment.json"',
            b"Content-Type: application/json", b"", sidecar,
            f"--{boundary}".encode(),
            b'Content-Disposition: form-data; name="pcm"; filename="segment.pcm"',
            b"Content-Type: application/octet-stream", b"", pcm,
            f"--{boundary}--".encode(), b"",
        ])
        return body, headers

    def send(self, pcm, sidecar, *, signed=None):
        body, headers = self.multipart(pcm, sidecar, signed)
        return self.request("POST", ENDPOINT, body, headers)


def expect(response, status, code=None):
    actual, value = response
    assert actual == status, (actual, value)
    if code:
        assert value["error"]["code"] == code, value
    return value


def check_ack(ack, pcm, sidecar):
    meta = json.loads(sidecar)
    assert ack == {
        "status": "stored", "receipt_id": stable_id(meta["device_id"], meta["recording_id"], meta["segment_seq"]),
        "device_id": meta["device_id"], "recording_id": meta["recording_id"],
        "segment_seq": meta["segment_seq"], "sha256": sha256(pcm), "pcm_bytes": len(pcm),
    }, ack


def wire_cases(client, recording):
    first = segment(recording)
    last = segment(recording, 1, complete=False, reboot=True)
    check_ack(expect(client.send(*last), 200), *last)
    print("PASS truncated final + uncertain clock in a new boot stored before sequence 0", flush=True)

    expect(client.send(first[0], changed(first[1], sha256="0" * 64)), 422, "CHECKSUM_MISMATCH")
    expect(client.send(first[0][:-2], changed(first[1], sha256=sha256(first[0][:-2]))),
           422, "PCM_LENGTH_MISMATCH")
    odd = last[0][:-1]
    expect(client.send(odd, changed(last[1], sha256=sha256(odd))), 422, "PCM_LENGTH_MISMATCH")
    bad_format = {"sample_rate": 8000, "bits": 16, "channels": 1}
    expect(client.send(first[0], changed(first[1], format=bad_format)), 422, "UNSUPPORTED_FORMAT")
    expect(client.send(first[0], changed(first[1], bookmarks=[FULL_BYTES // 2])), 422, "INVALID_BOOKMARK")
    print("PASS bad checksum, short complete PCM, odd truncated PCM, bad format and bad bookmark rejected", flush=True)

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: expect(client.send(*first), 200), range(4)))
    check_ack(receipts[0], *first)
    assert all(receipt == receipts[0] for receipt in receipts)
    equivalent = json.dumps(json.loads(first[1]), indent=2).encode()
    assert expect(client.send(first[0], equivalent), 200) == receipts[0]
    expect(client.send(first[0], changed(first[1], boot_id="different")), 409, "SEGMENT_CONFLICT")
    expect(client.send(*segment(recording, 2)), 409, "FINAL_SEGMENT_CONFLICT")
    print("PASS concurrent duplicate receipts, semantic JSON replay and key conflicts", flush=True)
    return first, last, receipts[0]


@contextmanager
def serve(root, port, extra=()):
    with (root / "intake-test.log").open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, str(HERE / "intake.py"), "--data-dir", str(root / "data"),
             "--port", str(port), *extra],
            stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def wait_ready(client, process):
    until = time.monotonic() + 12
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError("Intake exited during startup. See intake-test.log")
        try:
            expect(client.request("GET", "/healthz"), 200)
            return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError("Intake health check timed out")


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def run_worker(data, *extra):
    subprocess.run(
        [sys.executable, str(HERE / "worker.py"), "--data-dir", str(data),
         "--settle-seconds", "0", "--queue-grace-seconds", "0", "--once", *map(str, extra)],
        check=True, timeout=240, creationflags=subprocess.CREATE_NO_WINDOW,
    )


@contextmanager
def read_db(data):
    connection = sqlite3.connect((data / "intake.sqlite3").as_uri() + "?mode=ro", uri=True)
    try:
        yield connection
    finally:
        connection.close()


def test_interrupted_upload(root, client, data):
    def indexed(key):
        with read_db(data) as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM segments WHERE receipt_id = ?", (key,)
            ).fetchone()[0]

    for drop_mid_body in (True, False):
        recording = "dock-drop-body" if drop_mid_body else "dock-drop-receipt"
        key = stable_id(DEVICE, recording, 0)
        pair = segment(recording, complete=False)
        pending_pcm = root / (recording + ".pcm")
        pending_json = root / (recording + ".json")
        pending_pcm.write_bytes(pair[0])
        pending_json.write_bytes(pair[1])
        body, headers = client.multipart(*pair)
        connection = http.client.HTTPConnection(client.origin.hostname, client.origin.port, timeout=5)
        try:
            connection.putrequest("POST", ENDPOINT)
            connection.putheader("Content-Length", str(len(body)))
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders()
            connection.send(body[:len(body) // 2] if drop_mid_body else body)
            if not drop_mid_body:
                until = time.monotonic() + 5
                while not indexed(key) and time.monotonic() < until:
                    time.sleep(0.02)
                assert indexed(key) == 1
            # Simulate undock by closing the connection without consuming a receipt.
        finally:
            connection.close()
        assert indexed(key) == int(not drop_mid_body)
        pending = (pending_pcm.read_bytes(), pending_json.read_bytes())
        assert pending == pair
        check_ack(expect(client.send(*pending), 200), *pending)
        assert indexed(key) == 1
        pending_pcm.unlink()
        pending_json.unlink()
    print("PASS mid-body disconnect and lost receipt retain pending files until a validated retry", flush=True)


def result(data, recording):
    with read_db(data) as connection:
        row = connection.execute(
            """SELECT result_path FROM recordings
               WHERE device_id = ? AND recording_id = ? AND done_revision = revision""",
            (DEVICE, recording),
        ).fetchone()
    if row is None or row[0] is None:
        return None
    path = data / row[0]
    return path, json.loads(path.read_text(encoding="utf-8"))


def test_offline(root, device, port):
    pending = segment("offline", complete=False)
    audio_file = root / "pending.pcm"
    metadata_file = root / "pending.json"
    audio_file.write_bytes(pending[0])
    metadata_file.write_bytes(pending[1])
    saw_offline = threading.Event()

    def retry():
        for _ in range(40):
            pair = (audio_file.read_bytes(), metadata_file.read_bytes())
            try:
                ack = expect(device.send(*pair), 200)
            except OSError:
                saw_offline.set()
                time.sleep(0.25)
                continue
            check_ack(ack, *pair)
            audio_file.unlink()
            metadata_file.unlink()
            return
        raise TimeoutError("Segment was never acknowledged")

    with ThreadPoolExecutor(max_workers=1) as pool:
        flight = pool.submit(retry)
        assert saw_offline.wait(6), "Client did not see connection failure"
        assert (audio_file.read_bytes(), metadata_file.read_bytes()) == pending
        with serve(root, port) as process:
            wait_ready(device, process)
            flight.result(timeout=12)
            expect(device.send(*pending), 200)
    assert not audio_file.exists() and not metadata_file.exists()
    print("PASS PC offline, pending files retained, replay acknowledged after restart", flush=True)


def test_signed(root, certificate, tls_key, pin):
    root.mkdir()
    key_file = root / "test-keys.json"
    key_file.write_text(json.dumps({DEVICE: TEST_KEY.hex()}), encoding="utf-8")
    port = free_port()
    origin = f"{'https' if certificate else 'http'}://127.0.0.1:{port}"
    unsigned = Device(origin, certificate=certificate, pin=pin)
    signed = Device(origin, TEST_KEY, certificate, pin)
    extra = ["--hmac", "--hmac-keys", str(key_file)]
    if certificate:
        extra.extend(["--tls-cert", str(certificate), "--tls-key", str(tls_key)])
    pair = segment("signed", complete=False)
    with serve(root, port, extra) as process:
        wait_ready(signed, process)
        if certificate:
            clock = expect(signed.request("GET", "/v1/time"), 200)
            assert isinstance(clock["unix_time"], int) and abs(clock["unix_time"] - time.time()) < 5
        expect(unsigned.send(*pair), 401, "INVALID_SIGNATURE")
        expect(signed.send(*pair, signed="0" * 64), 401, "INVALID_SIGNATURE")
        wrong_key = Device(origin, bytes.fromhex("31" * 32), certificate, pin)
        expect(wrong_key.send(*pair), 401, "INVALID_SIGNATURE")
        # Independent wire-vector calculation, without the production signing function.
        message = b"wearable-v1\nPOST\n/v1/segments\n%s\n%s\n" % (
            hashlib.sha256(pair[1]).hexdigest().encode("ascii"),
            hashlib.sha256(pair[0]).hexdigest().encode("ascii"),
        )
        mac = hmac.new(TEST_KEY, message, hashlib.sha256).hexdigest()
        expect(signed.send(pair[0], changed(pair[1], boot_id="tampered"), signed=mac),
               401, "INVALID_SIGNATURE")
        expect(signed.send(b"\0\0" + pair[0][2:], pair[1], signed=mac), 422, "CHECKSUM_MISMATCH")
        expect(signed.send(*segment("unknown", complete=False, device="other")), 401, "INVALID_SIGNATURE")
        check_ack(expect(signed.send(*pair, signed=mac), 200), *pair)
        if certificate:
            bad_pin = Device(origin, TEST_KEY, certificate, "0" * 64)
            try:
                bad_pin.send(*pair)
            except ssl.SSLError:
                pass
            else:
                raise AssertionError("Client accepted the wrong TLS pin")
    print("PASS HMAC valid/invalid/unknown-device and tampering cases", flush=True)
    if certificate:
        print("PASS HTTPS with pinned self-signed certificate and wrong-pin rejection", flush=True)


def selftest(root, args):
    port = free_port()
    client = Device(f"http://127.0.0.1:{port}")
    data = root / "data"
    with serve(root, port) as process:
        wait_ready(client, process)
        expect(client.request("POST", ENDPOINT, b"--test\r\n",
                              {"Content-Type": "multipart/form-data; boundary=test"}),
               400, "INVALID_MULTIPART")
        first, last, receipt = wire_cases(client, "ordered")
        expect(client.send(*segment("mic-unsigned", complete=False)), 403, "SECURE_MIC_REQUIRED")
        other_device = segment("ordered", complete=False, device="other")
        check_ack(expect(client.send(*other_device), 200), *other_device)
        gap = segment("gap", 1, complete=False)
        check_ack(expect(client.send(*gap), 200), *gap)
        with read_db(data) as connection:
            assert connection.execute("SELECT count(*) FROM segments").fetchone()[0] == 4
            assert connection.execute("SELECT SUM(done_revision) FROM recordings").fetchone()[0] == 0
        print("PASS same recording ID across devices, durable backlog while worker is stopped", flush=True)

    with serve(root, port) as process:
        wait_ready(client, process)
        assert expect(client.send(*first), 200) == receipt
        filenames = [entry for entry in (data / "segments").iterdir()]
        assert len(filenames) == 8
        assert (data / "segments" / (receipt["receipt_id"] + ".json")).read_bytes() == first[1]
        print("PASS forced process restart preserves receipts, deduplication and original sidecar", flush=True)
        test_interrupted_upload(root, client, data)

        interrupted = segment("storage-failure", complete=False)
        base = stable_id(DEVICE, "storage-failure", 0)
        blocker = data / "segments" / f"{base}.json.tmp"
        blocker.mkdir()
        expect(client.send(*interrupted), 503, "STORAGE_UNAVAILABLE")
        with read_db(data) as connection:
            assert connection.execute("SELECT COUNT(*) FROM segments WHERE receipt_id = ?", (base,)).fetchone()[0] == 0
        assert (data / "segments" / f"{base}.pcm").exists()
        blocker.rmdir()
        check_ack(expect(client.send(*interrupted), 200), *interrupted)
        print("PASS sidecar write failure produces no ack or index row, retry replaces orphaned files", flush=True)

        run_worker(data, "--queue-grace-seconds", "120")
        assert result(data, "gap") is None
        path, value = result(data, "ordered")
        assert [item["segment_seq"] for item in value["segments"]] == [0, 1]
        assert value["truncated_final"] and value["trust"] == "untrusted_observation"
        with wave.open(str(path.parent / value["wav_file"]), "rb") as wav:
            assert (wav.getframerate(), wav.getsampwidth(), wav.getnchannels()) == (RATE, 2, 1)
            assert wav.readframes(wav.getnframes()) == first[0] + last[0]
        late = segment("gap")
        check_ack(expect(client.send(*late), 200), *late)
        run_worker(data)
        assert result(data, "gap")[1]["revision"] == 2
        print("PASS queue waits for gaps and stitches verified PCM in sequence order byte-for-byte", flush=True)

        if args.model_dir:
            if args.speech_wav:
                with wave.open(str(args.speech_wav), "rb") as wav:
                    assert (wav.getframerate(), wav.getsampwidth(), wav.getnchannels()) == (RATE, 2, 1)
                    speech = wav.readframes(wav.getnframes())
                pair = segment("speech", complete=False, speech=speech)
                check_ack(expect(client.send(*pair), 200), *pair)
            run_worker(data, "--model-dir", args.model_dir, "--no-defer-during-drain")
            assert result(data, "ordered")[1]["engine"] == "faster-whisper"
            if args.speech_wav:
                value = result(data, "speech")[1]
                assert value["engine"] == "faster-whisper" and value["utterances"], value
                print("PASS synthetic speech transcription:", " ".join(span["text"] for span in value["utterances"]), flush=True)
            print("PASS local CPU faster-whisper runs and upgrades stub output", flush=True)

    test_offline(root, client, port)
    test_signed(root / "signed", args.certificate, args.tls_key, args.pin_sha256)


def full_day(client, dashboard, device, chosen_day, segments):
    origin = dashboard.origin.geturl().rstrip("/")
    headers = {"Origin":origin,"X-Wearable-Dashboard":"1","Content-Type":"application/json"}
    overview = expect(dashboard.request("GET","/api/overview?device="+device),200)
    current = next((row["desired"] for row in overview["devices"] if row["id"]==device),None)
    settings = {"expected_revision":current["revision"] if current else 0,"segment_seconds":120,
                "recording_enabled":True,"tx_quarter_dbm":44,"led_brightness":100,"voice_sensitivity":50}
    revision = expect(dashboard.request("PUT",f"/api/devices/{device}/settings",encode(settings),headers),200)["revision"]
    boot = "bench-"+uuid.uuid4().hex[:10]
    prefix = f"sim-day-{chosen_day.isoformat()}-{boot[6:]}"
    midnight = datetime.combine(chosen_day,clock_time())
    path = "/v1/device/status"

    def report(queued, voltage, percent):
        body = encode({"device_id":device,"boot_id":boot,"sent_at_ms":int(time.time()*1000),
                       "firmware_version":"1.2.0","battery_adc_mv":2060,"battery_mv":4120,
                       "undocked_battery_mv":voltage,"battery_pct":percent,"docked":True,
                       "charging":True,"charge_state":"charging","under_charge":True,
                       "sd_free_bytes":18*2**30,"queue_count":queued,"recording_enabled":True,
                       "recording_active":False,"rssi_dbm":-54,"applied_revision":revision})
        expect(client.request("POST",path,body,{"Content-Type":"application/json",
               "X-Wearable-Signature":control_signature(client.key,path,body)}),200)

    report(segments,3930,75)
    pcm = (b"\0\0"*RATE*119) + (b"\x01\0\xff\xff"*(RATE//2))
    # Spread genuine two-minute segments across the day, with gaps between sessions.
    group = min(35,max(1,segments//5))
    clusters = (segments+group-1)//group
    spare = max(0,1440-2*segments)
    gap = min(60,spare//max(1,clusters+1))
    start = min(420,max(0,spare-gap*(clusters-1))//2)
    for i in range(segments):
        name = f"{prefix}-{i//group:02d}"
        pos = midnight+timedelta(minutes=start+i*2+(i//group)*gap)
        mv = round(3930-(3930-3500)*i/max(1,segments-1))
        _, meta = segment(name,i%group,device=device,speech=pcm)
        raw = changed(meta,boot_id=boot,start_time=pos.astimezone().isoformat(),
                      monotonic_sample_offset=i*120*RATE,settings_revision=revision,
                      battery_mv=mv,bookmarks=[RATE*24] if i%3==0 else [])
        expect(client.send(pcm,raw),200)
        if (i+1)%100==0 or i+1==segments:
            print(f"{i+1:,}/{segments:,} segments uploaded",flush=True)
    report(0,3500,8)
    print(f"Dock sync complete for {device} on {chosen_day}: {segments:,} two-minute segments",flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Run the upload cases against an already running server")
    parser.add_argument("--test-root", type=Path, help="Directory in which to preserve self-test logs and SQLite files")
    parser.add_argument("--model-dir", type=Path, help="Include actual local CPU faster-whisper in the self-test")
    parser.add_argument("--speech-wav", type=Path, help="Optional synthetic 16 kHz mono s16 WAV for speech recognition")
    parser.add_argument("--key-file", type=Path, help="JSON device key map for --url")
    parser.add_argument("--certificate", type=Path, help="Self-signed server certificate in PEM")
    parser.add_argument("--pin-sha256", help="Lowercase SHA-256 of the certificate DER")
    parser.add_argument("--tls-key", type=Path, help="Server key for the HTTPS self-test only")
    parser.add_argument("--full-day", metavar="DEVICE", help="Upload a full synthetic day to disposable intake and dashboard instances")
    parser.add_argument("--segments", type=int, default=700, help="Number of two-minute segments for --full-day (1–720)")
    parser.add_argument("--day", type=date.fromisoformat, default=date.today(), help="Fixture capture date, YYYY-MM-DD")
    parser.add_argument("--dashboard-url", default="http://127.0.0.1:8766", help="Disposable local dashboard URL for --full-day")
    args = parser.parse_args()
    if bool(args.certificate) != bool(args.pin_sha256) or (args.certificate and not args.url and not args.tls_key):
        parser.error("TLS testing requires --certificate and --pin-sha256, plus --tls-key for the self-test")
    if args.full_day:
        import re
        if not (args.url and args.url.startswith("https://") and args.key_file and args.certificate):
            parser.error("--full-day needs --url with HTTPS, --key-file, --certificate, and --pin-sha256")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",args.full_day) or not 1 <= args.segments <= 720:
            parser.error("Use a valid device identifier and 1–720 segments")
        key = bytes.fromhex(json.loads(args.key_file.read_text(encoding="utf-8"))[args.full_day])
        full_day(Device(args.url,key,args.certificate,args.pin_sha256),Device(args.dashboard_url),
                 args.full_day,args.day,args.segments)
    elif args.url:
        key = bytes.fromhex(json.loads(args.key_file.read_text(encoding="utf-8"))[DEVICE]) if args.key_file else None
        wire_cases(Device(args.url, key, args.certificate, args.pin_sha256), uuid.uuid4().hex)
    elif args.test_root:
        args.test_root.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="wearable-test-", dir=args.test_root)).resolve()
        print(f"Test evidence: {root}", flush=True)
        selftest(root, args)
    else:
        with tempfile.TemporaryDirectory(prefix="wearable-test-") as folder:
            selftest(Path(folder), args)


if __name__ == "__main__":
    main()

