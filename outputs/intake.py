"""Windows LAN intake. Run as a process separate from worker.py."""
import argparse
import asyncio
from contextlib import redirect_stderr
import hmac
from ipaddress import ip_address
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
import uvicorn

from protocol import (
    ENDPOINT, FULL_BYTES, MAX_BODY, MAX_METADATA, RATE, SAMPLE_BYTES,
    Rejected, parse_metadata, sha256, signature, unique_object,
)
from ima_adpcm import decode
from storage import Store
from device_control import latest, register_routes, report_failure

LOG = logging.getLogger("wearable")


def load_keys(path):
    keys = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(keys, dict) or not keys:
        raise ValueError("HMAC configuration must map one or more device IDs to hex keys")
    for device, secret in keys.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", device):
            raise ValueError("Invalid device ID in HMAC configuration")
        if not isinstance(secret, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", secret):
            raise ValueError("Each HMAC key must encode exactly 32 bytes as hex")
    return {device: bytes.fromhex(secret) for device, secret in keys.items()}


def verify_and_store(store, keys, signed, raw, audio, state=None, declared_device=None):
    meta = parse_metadata(raw)
    if declared_device is not None and declared_device != meta.device_id:
        raise Rejected(400, "DEVICE_MISMATCH", "Upload device header differs from the signed metadata")
    if meta.recording_id.startswith("mic-") and (not keys or state is None or not state.secure):
        raise Rejected(403, "SECURE_MIC_REQUIRED", "Microphone uploads require HTTPS and device HMAC")
    if keys is not None:
        secret = keys.get(meta.device_id)
        if secret is None or not re.fullmatch(r"[a-f0-9]{64}", signed):
            raise Rejected(401, "INVALID_SIGNATURE", "A valid device signature is required")
        if not hmac.compare_digest(signature(secret, raw, meta.sha256), signed):
            raise Rejected(401, "INVALID_SIGNATURE", "A valid device signature is required")
        if declared_device is None:
            LOG.warning("Legacy signed upload from %s omitted X-Wearable-Device", meta.device_id)
    if state is not None:
        state.device_id = meta.device_id

    expected_bytes = FULL_BYTES if meta.segment_seconds is None else RATE * SAMPLE_BYTES * meta.segment_seconds
    if meta.settings_revision is not None:
        with store.connect() as connection:
            settings = latest(connection, meta.device_id, meta.settings_revision)
        if settings is None:
            raise Rejected(409, "UNKNOWN_SETTINGS_REVISION", "Settings revision is unavailable")
        segment_seconds = settings["segment_seconds"]
        if meta.segment_seconds is not None and meta.segment_seconds != segment_seconds:
            raise Rejected(422, "SEGMENT_SETTINGS_MISMATCH", "Chunk length differs from the signed settings revision")
        expected_bytes = RATE * SAMPLE_BYTES * segment_seconds

    if (meta.format.sample_rate, meta.format.bits, meta.format.channels) != (RATE, 16, 1):
        raise Rejected(422, "UNSUPPORTED_FORMAT", "Phase 1 requires 16 kHz signed little-endian 16-bit mono PCM")
    wire_bytes = len(audio)
    if meta.codec == "ima_adpcm":
        if sha256(audio) != meta.sha256:
            raise Rejected(422, "CHECKSUM_MISMATCH", "The transmitted audio SHA-256 differs from the sidecar")
        try:
            audio = decode(audio, expected_bytes // SAMPLE_BYTES)
        except ValueError as exc:
            raise Rejected(422, "INVALID_ADPCM", "ADPCM blocks do not match the signed capture length") from exc
    if (meta.complete and len(audio) != expected_bytes) or (
        not meta.complete and (not 0 < len(audio) < expected_bytes or len(audio) % SAMPLE_BYTES)
    ):
        raise Rejected(422, "PCM_LENGTH_MISMATCH", "PCM must contain the required number of whole samples")
    if any(offset >= len(audio) // SAMPLE_BYTES for offset in meta.bookmarks):
        raise Rejected(422, "INVALID_BOOKMARK", "Bookmark offsets must point to a sample in this segment")
    if meta.codec != "ima_adpcm" and sha256(audio) != meta.sha256:
        raise Rejected(422, "CHECKSUM_MISMATCH", "The calculated PCM SHA-256 differs from the sidecar")
    return store.put(meta, raw, audio, wire_bytes=wire_bytes if meta.codec == "ima_adpcm" else None)


def create_app(data_dir, keys=None, *, allow_legacy_signed_upload=False):
    store = Store(data_dir)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    register_routes(app, store, keys)
    active_uploads = 0

    def log_failure(device, code, source):
        with store.connect() as connection:
            report_failure(connection, device, code, source)

    @app.exception_handler(Rejected)
    async def rejected(request, exc):
        if request.url.path.startswith(("/v1/segments", "/v1/device/")):
            try:
                path = request.url.path
                source = ("intake-upload" if path.startswith("/v1/segments") else
                          "intake-status" if path == "/v1/device/status" else "intake-control")
                await run_in_threadpool(log_failure, getattr(request.state, "device_id", None), exc.code, source)
            except sqlite3.Error:
                LOG.warning("Could not persist intake failure event")
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status,
                            headers={"Connection": "close"} if exc.code in ("UPLOAD_READ_TIMEOUT", "CLIENT_DISCONNECT") else None)

    @app.get("/healthz")
    async def health():
        return {"status": "up"}

    @app.get("/v1/time")
    async def server_time():
        return {"unix_time": int(time.time()), "protocol": 2, "battery_status": 1, "codecs": ["pcm_s16le", "ima_adpcm"]}

    @app.post(ENDPOINT)
    async def upload(request: Request):
        signed = request.headers.get("x-wearable-signature", "")
        declared = request.headers.get("x-wearable-device")
        if declared and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", declared):
            request.state.device_id = declared
        if keys is not None:
            if (not re.fullmatch(r"[a-f0-9]{64}", signed) or
                    (declared is None and not allow_legacy_signed_upload) or
                    (declared is not None and declared not in keys)):
                raise Rejected(401, "INVALID_SIGNATURE", "A provisioned device header and signature are required")
        media, options = parse_options_header(request.headers.get("content-type"))
        if media != b"multipart/form-data" or not options.get(b"boundary"):
            raise Rejected(415, "EXPECTED_MULTIPART", "Send multipart/form-data with a boundary")
        if len(options[b"boundary"]) > 70:
            raise Rejected(400, "INVALID_MULTIPART", "Multipart boundary is too long")
        length = request.headers.get("content-length")
        if length is not None and (not length.isascii() or not length.isdecimal()):
            raise Rejected(400, "INVALID_LENGTH", "Invalid Content-Length")
        if length is not None and (len(length) > 10 or int(length) > MAX_BODY):
            raise Rejected(413, "UPLOAD_TOO_LARGE", "Upload exceeds the body limit")

        nonlocal active_uploads
        started = time.perf_counter()
        first_byte = body_end = None
        outcome = "error"
        received = 0
        too_large = False
        tail = b""
        closing_boundary = b"\r\n--" + options[b"boundary"] + b"--"
        tail_size = len(closing_boundary) + 2

        async def limited_receive():
            nonlocal received, too_large, tail, first_byte, body_end, outcome
            budget = min(15, max(0, 600 - (time.perf_counter() - started)))
            try:
                message = await asyncio.wait_for(request.receive(), timeout=budget)
            except (asyncio.TimeoutError, TimeoutError):
                outcome = "server_read_timeout"
                raise MultiPartException("Upload read timed out") from None
            if message["type"] == "http.disconnect":
                outcome = "client_disconnect"
                raise MultiPartException("Client disconnected")
            chunk = message.get("body", b"")
            if chunk and first_byte is None:
                first_byte = time.perf_counter()
            received += len(chunk)
            if received > MAX_BODY:
                too_large = True
                raise MultiPartException("Upload exceeds the body limit")
            tail = (tail + chunk[-tail_size:])[-tail_size:]
            if message["type"] == "http.request" and not message.get("more_body"):
                body_end = time.perf_counter()
                if not tail.endswith((closing_boundary, closing_boundary + b"\r\n")):
                    raise MultiPartException("Missing closing multipart boundary")
            return message

        limited = Request(request.scope, receive=limited_receive)
        active_uploads += 1
        try:
            async with limited.form(max_files=2, max_fields=0, max_part_size=MAX_METADATA) as form:
                fields = form.multi_items()
                parts = dict(fields)
                if len(fields) != 2 or set(parts) != {"metadata", "pcm"} or not all(
                    isinstance(part, UploadFile) for part in parts.values()
                ):
                    raise Rejected(400, "INVALID_MULTIPART", "Send exactly two file parts named metadata and pcm")
                raw = await parts["metadata"].read(MAX_METADATA + 1)
                if len(raw) > MAX_METADATA:
                    raise Rejected(413, "UPLOAD_TOO_LARGE", "Sidecar exceeds the metadata limit")
                audio = await parts["pcm"].read(FULL_BYTES + 1)
            request.state.secure = request.url.scheme == "https"
            result = await run_in_threadpool(
                verify_and_store, store, keys, signed, raw, audio, request.state, declared
            )
            outcome = result["status"]
            return JSONResponse(result, status_code=410) if outcome == "deleted" else result
        except Rejected as exc:
            outcome = exc.code
            raise
        except (HTTPException, MultipartParseError, MultiPartException) as exc:
            if outcome == "server_read_timeout":
                raise Rejected(408, "UPLOAD_READ_TIMEOUT", "Intake timed out waiting for the upload body") from exc
            if outcome == "client_disconnect":
                raise Rejected(499, "CLIENT_DISCONNECT", "Client interrupted the upload body") from exc
            if too_large:
                raise Rejected(413, "UPLOAD_TOO_LARGE", "Upload exceeds the body limit") from exc
            raise Rejected(400, "INVALID_MULTIPART", "Multipart body could not be parsed") from exc
        except (OSError, sqlite3.Error) as exc:
            outcome = "storage_failure"
            LOG.error("Storage failure (%s)", type(exc).__name__)
            raise Rejected(503, "STORAGE_UNAVAILABLE", "Storage did not commit the segment. Retry later.") from exc

        finally:
            finished = time.perf_counter()
            receive_end = body_end or finished
            server_state = getattr(app.state, "server_state", None)
            LOG.info("Upload outcome=%s body_bytes=%d first_byte_ms=%s receive_KiB_s=%.1f "
                     "post_receive_ms=%.1f active_uploads=%d open_connections=%s",
                     outcome, received, round((first_byte - started) * 1000, 1) if first_byte else "-",
                     received / 1024 / max(.001, receive_end - started),
                     (finished - receive_end) * 1000, active_uploads,
                     len(server_state.connections) if server_state is not None else "-")
            active_uploads -= 1

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--hmac", action="store_true", help="Require per-device request signatures")
    parser.add_argument("--hmac-keys", type=Path)
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument("--insecure-bench", action="store_true", help="Allow insecure synthetic-only LAN bench intake")
    # TODO: Review removal by 2027-01-15 after verifying the strict rollout.
    parser.add_argument("--allow-legacy-signed-upload", action="store_true",
                        help="Temporarily accept older signed firmware without X-Wearable-Device")
    args = parser.parse_args()
    if args.hmac != bool(args.hmac_keys):
        parser.error("--hmac and --hmac-keys must be supplied together")
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error("--tls-cert and --tls-key must be supplied together")
    try:
        loopback = ip_address(args.host).is_loopback
    except ValueError:
        loopback = args.host.casefold() == "localhost"
    if not loopback and not (args.tls_cert and args.hmac) and not args.insecure_bench:
        parser.error("LAN intake requires TLS and HMAC. Use --insecure-bench only for synthetic testing.")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with (args.data_dir / "intake-startup.log").open("a", buffering=1, encoding="utf-8",
                                                   errors="backslashreplace") as log, redirect_stderr(log):
        print(time.strftime("[%Y-%m-%d %H:%M:%S %z] Intake launch"), file=log)
        try:
            keys = load_keys(args.hmac_keys) if args.hmac else None
            logging.basicConfig(level=logging.INFO, stream=log)
            app = create_app(args.data_dir, keys, allow_legacy_signed_upload=args.allow_legacy_signed_upload)
            server = uvicorn.Server(uvicorn.Config(
                app,
                host=args.host, port=args.port,
                ssl_certfile=args.tls_cert, ssl_keyfile=args.tls_key, access_log=False,
                proxy_headers=False, limit_concurrency=12, timeout_keep_alive=15,
            ))
            app.state.server_state = server.server_state
            server.run()
        except Exception:
            traceback.print_exc(file=log)
            raise


if __name__ == "__main__":
    main()

