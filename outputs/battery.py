"""Signed wearable battery observations and local-day estimates."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from protocol import Identifier, Offset

CURVE = ((3300, 0), (3500, 5), (3700, 20), (3800, 45), (3900, 65),
         (4000, 82), (4100, 94), (4200, 100))

SCHEMA = """
CREATE TABLE IF NOT EXISTS battery_samples(
    device_id TEXT NOT NULL, boot_id TEXT NOT NULL, uptime_ms INTEGER NOT NULL,
    wall_ms INTEGER, mv INTEGER, activity TEXT NOT NULL, rssi INTEGER, docked INTEGER NOT NULL,
    PRIMARY KEY(device_id, boot_id, uptime_ms)
);
CREATE INDEX IF NOT EXISTS battery_device_wall ON battery_samples(device_id, wall_ms);
"""


class BatterySample(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    boot_id: Identifier
    uptime_ms: Offset
    wall_ms: int | None = Field(default=None, ge=1767225600000, lt=4102444800000)
    mv: int | None = Field(default=None, ge=3000, le=4350)
    activity: Literal["recording", "sd_write", "wifi_connecting", "uploading", "idle"]
    rssi: int | None = Field(default=None, ge=-127, le=0)
    docked: bool


def save_samples(db, device, samples):
    db.executemany("""INSERT OR IGNORE INTO battery_samples
        (device_id,boot_id,uptime_ms,wall_ms,mv,activity,rssi,docked) VALUES (?,?,?,?,?,?,?,?)""",
        ((device,s.boot_id,s.uptime_ms,s.wall_ms,s.mv,s.activity,s.rssi,s.docked) for s in samples))


def percent(mv):
    if mv is None:
        return None
    for (lo, low), (hi, high) in zip(CURVE, CURVE[1:]):
        if mv <= hi:
            return low + max(0, mv-lo)*(high-low)//(hi-lo)
    return 100


def estimate(samples):
    latest = samples[-1] if samples else None
    level = percent(latest["mv"]) if latest else None
    result = {"percent": level, "drain_per_hour": None, "hours_remaining": None}
    if level is None or latest["docked"]:
        return result
    run = [latest]
    for row in reversed(samples[:-1]):
        gap = run[-1]["uptime_ms"]-row["uptime_ms"]
        if (row["boot_id"] != latest["boot_id"] or row["docked"] or row["mv"] is None
                or not 0 < gap <= 180000 or latest["uptime_ms"]-row["uptime_ms"] > 3600000):
            break
        run.append(row)
    hours = (latest["uptime_ms"]-run[-1]["uptime_ms"])/3600000
    if hours >= .5:
        drain = (percent(run[-1]["mv"])-level)/hours
        if drain >= 1:
            result.update(drain_per_hour=round(drain, 1), hours_remaining=round(level/drain, 1))
    return result


def day_samples(db, device, start, end):
    rows = db.execute("""WITH timed AS (
        SELECT s.*, COALESCE(s.wall_ms, CASE WHEN o.collision IS NOT 1
            THEN s.uptime_ms+c.offset_ms END) AS captured_ms
        FROM battery_samples s
        LEFT JOIN boot_clock c USING(device_id,boot_id)
        LEFT JOIN boot_observations o USING(device_id,boot_id)
        WHERE s.device_id=? AND (s.wall_ms IS NULL OR (s.wall_ms>=? AND s.wall_ms<?))
    ) SELECT boot_id,uptime_ms,captured_ms/1000.0 AS time,mv,activity,rssi,docked
        FROM timed WHERE captured_ms>=? AND captured_ms<? ORDER BY captured_ms,boot_id,uptime_ms""",
        (device,start*1000,end*1000,start*1000,end*1000))
    samples = [dict(row) for row in rows]
    return {"samples": samples, **estimate(samples)}
