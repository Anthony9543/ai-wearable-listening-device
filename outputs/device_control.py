"""Versioned wearable device controls and strict status payloads."""
import hmac
import json
import logging
import re
import time
from typing import Annotated, Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from battery import BatterySample, save_samples
from capture_time import observe_status
from protocol import Identifier, Offset, Rejected, control_signature, unique_object

STATUS = "/v1/device/status"
SETTINGS = "/v1/device/settings"
TX_VALUES = {8, 20, 28, 34, 44, 52, 60, 68, 74, 76, 78}


class DeviceEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: Identifier
    boot_id: Identifier
    sent_at_ms: Offset


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    recording_enabled: bool = True
    tx_quarter_dbm: int = 44
    segment_seconds: int = Field(ge=15, le=300, default=300)
    led_brightness: int = Field(ge=0, le=100, default=100)
    voice_sensitivity: int = Field(ge=0, le=100, default=50)


class DeviceStatus(DeviceEnvelope):
    firmware_version: Identifier
    battery_sense: Literal["connected", "not_connected"] | None = None
    battery_samples: list[BatterySample] = Field(default_factory=list, max_length=12)
    boot_ms: Offset | None = None
    battery_mv: Annotated[int, Field(ge=0, le=6000)] | None
    battery_adc_mv: Annotated[int, Field(ge=0, le=3300)] | None
    battery_pct: Annotated[int, Field(ge=0, le=100)] | None
    docked: bool
    dock_id: Identifier | None = None
    dock_started_ms: Offset | None = None
    dock_boundary_unknown: Literal[True] | None = None
    charging: bool | None
    charge_state: Literal["charging", "done", "fault", "not_docked", "bench"] | None = None
    bench: bool = False
    under_charge: bool | None = None
    undocked_battery_mv: Annotated[int, Field(ge=0, le=6000)] | None = None
    undocked_battery_at_ms: Offset | None = None
    undocked_battery_boot_ms: Offset | None = None
    sd_free_bytes: Offset | None
    sd_total_bytes: Offset | None = None
    queue_count: Offset | None
    recording_enabled: bool
    recording_active: bool
    recorded_while_undocked: bool | None = None
    uploading: bool | None = None
    storage_full: bool | None = None
    low_battery: bool | None = None
    rssi_dbm: Annotated[int, Field(ge=-127, le=0)] | None
    applied_revision: Offset
    segment_source: Literal["default", "nvs"] | None = None
    applied_config: SettingsPatch | None = None
    last_error: Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,64}$")] | None = None
    rejected_count: Offset | None = None
    unrecovered_count: Offset | None = None
    bad_seal_groups: Offset | None = None
    terminal_recording: Identifier | None = None
    drain_kib_s: Offset | None = None
    drain_total: Offset | None = None
    drain_processed: Offset | None = None
    speech_pending: Offset | None = None
    speech_processed: Offset | None = None
    reset_reason: Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,32}$")] | None = None
    reset_count: Offset | None = None
    last_rejected_code: Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,64}$")] | None = None
    effective_tx_quarter_dbm: Annotated[int, Field(ge=0, le=100)] | None = None
    tx_power_source: Literal["bench_override", "device_settings"] | None = None


def latest(connection, device, revision=None):
    if revision is None:
        row = connection.execute(
            "SELECT revision, payload FROM device_settings WHERE device_id=? ORDER BY revision DESC LIMIT 1",
            (device,),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT revision, payload FROM device_settings WHERE device_id=? AND revision=?",
            (device, revision),
        ).fetchone()
    if row:
        return {"revision": row["revision"], **json.loads(row["payload"])}
    return {"revision": 0, **SettingsPatch().model_dump()} if revision in (None, 0) else None


def report_failure(connection, device, code, source):
    connection.execute(
        "INSERT INTO failures(happened, device_id, code, source) VALUES (?, ?, ?, ?)",
        (time.time(), device, code, source),
    )
    connection.execute("DELETE FROM failures WHERE id <= (SELECT MAX(id)-1000 FROM failures)")


def save_status(store, model):
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT sent_ms,payload FROM device_status WHERE device_id=?", (model.device_id,)
        ).fetchone()
        optional = ("recorded_while_undocked", "uploading", "storage_full", "low_battery", "segment_source", "unrecovered_count", "drain_kib_s",
                    "drain_total", "drain_processed", "speech_pending", "speech_processed", "boot_ms", "terminal_recording", "bad_seal_groups")
        fields = model.model_dump(exclude={key for key in optional if getattr(model, key) is None})
        fields.pop("battery_samples")
        if model.battery_sense is None:
            fields.pop("battery_sense")
        if model.dock_id is None and model.dock_started_ms is None:
            del fields["dock_id"], fields["dock_started_ms"]
        if model.dock_boundary_unknown is None:
            del fields["dock_boundary_unknown"]
        elif not model.bench and (not model.docked or "dock_id" in fields):
            raise Rejected(422, "INVALID_DOCK_BOUNDARY", "An unknown boundary requires a docked report without an ID")
        payload = json.dumps(fields, separators=(",", ":"), ensure_ascii=False)
        if previous and model.sent_at_ms <= previous["sent_ms"]:
            if model.sent_at_ms == previous["sent_ms"] and payload == previous["payload"]:
                save_samples(connection, model.device_id, model.battery_samples)
                return {"stored": True}
            raise Rejected(409, "STALE_STATUS", "A newer status is already stored")
        if latest(connection, model.device_id, model.applied_revision) is None and model.last_error != "SETTINGS_REVISION_REGRESSED":
            raise Rejected(409, "UNKNOWN_SETTINGS_REVISION", "Settings revision is unavailable")
        if model.bench and (model.dock_boundary_unknown or "dock_id" in fields):
            logging.getLogger(__name__).info("Bench dock status accepted without creating a review boundary")
        if model.dock_boundary_unknown and not model.bench:
            connection.execute("INSERT OR IGNORE INTO dock_boundary_ambiguities VALUES (?,?,?)",
                               (model.device_id, model.boot_id, model.sent_at_ms))
        if "dock_id" in fields and not model.bench:
            if (not model.docked or model.dock_id is None or model.dock_started_ms is None
                    or not 0 < model.dock_started_ms <= model.sent_at_ms):
                raise Rejected(422, "INVALID_DOCK_BOUNDARY", "A dock boundary requires a dock ID and start time")
            boundary = connection.execute(
                "SELECT started_ms FROM dock_boundaries WHERE device_id=? AND dock_id=?",
                (model.device_id, model.dock_id),
            ).fetchone()
            if boundary and boundary["started_ms"] != model.dock_started_ms:
                raise Rejected(409, "DOCK_BOUNDARY_CHANGED", "This dock ID already has a start time")
            if not boundary:
                latest_boundary = connection.execute(
                    "SELECT MAX(started_ms) FROM dock_boundaries WHERE device_id=?", (model.device_id,)
                ).fetchone()[0]
                if latest_boundary is None or model.dock_started_ms > latest_boundary:
                    connection.execute("INSERT INTO dock_boundaries VALUES (?,?,?)",
                                       (model.device_id, model.dock_id, model.dock_started_ms))
        if model.boot_ms is not None:
            observe_status(connection, model.device_id, model.boot_id, model.sent_at_ms, model.boot_ms)
        save_samples(connection, model.device_id, model.battery_samples)
        connection.execute(
            """INSERT INTO device_status VALUES (?,?,?,?) ON CONFLICT(device_id)
               DO UPDATE SET sent_ms=excluded.sent_ms,seen_at=excluded.seen_at,payload=excluded.payload""",
            (model.device_id, model.sent_at_ms, time.time(), payload),
        )
        if model.last_error and (not previous or json.loads(previous["payload"])["last_error"] != model.last_error):
            report_failure(connection, model.device_id, model.last_error, "device")
    return {"stored": True}


def register_routes(app, store, keys):
    from starlette.concurrency import run_in_threadpool

    async def verified(request, schema, path):
        if not keys or request.url.scheme != "https":
            raise Rejected(403, "SECURE_CONTROL_REQUIRED", "Device controls require HTTPS and HMAC")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise Rejected(413, "CONTROL_TOO_LARGE", "Control body exceeds 4096 bytes")
            body.extend(chunk)
        try:
            raw = bytes(body)
            parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("device_id"), str):
                raise ValueError("Missing device identity")
        except (ValueError, RecursionError) as exc:
            raise Rejected(422, "INVALID_CONTROL", "Control body must be a valid JSON object") from exc
        secret = keys.get(parsed["device_id"])
        supplied = request.headers.get("x-wearable-signature", "")
        if not secret or not re.fullmatch(r"[a-f0-9]{64}", supplied) or not hmac.compare_digest(
            supplied, control_signature(secret, path, raw)
        ):
            raise Rejected(401, "INVALID_SIGNATURE", "A valid device signature is required")
        request.state.device_id = parsed["device_id"]
        try:
            model = schema.model_validate(parsed)
        except ValidationError as exc:
            raise Rejected(422, "INVALID_CONTROL", "Control fields do not match the schema") from exc
        if abs(time.time() * 1000 - model.sent_at_ms) > 120_000:
            raise Rejected(401, "STALE_CONTROL", "Synchronize the device clock before retrying")
        return model

    @app.post(STATUS)
    async def status(request: Request):
        model = await verified(request, DeviceStatus, STATUS)
        return await run_in_threadpool(save_status, store, model)

    def read_settings(device):
        with store.connect() as connection:
            return latest(connection, device)

    @app.post(SETTINGS)
    async def settings(request: Request):
        model = await verified(request, DeviceEnvelope, SETTINGS)
        return await run_in_threadpool(read_settings, model.device_id)

