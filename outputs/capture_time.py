import logging
import re

MAX_OFFSET_JUMP_MS = 5000
LOG = logging.getLogger(__name__)
IDENTITY = re.compile(r"^(?:mic|sim)-[0-9a-f]{12}-([0-9a-f]{16})-([0-9]{1,20})$")


def mark_collision(db, device, boot):
    db.execute("""INSERT INTO boot_observations(device_id,boot_id,collision) VALUES (?,?,1)
        ON CONFLICT(device_id,boot_id) DO UPDATE SET collision=1""", (device, boot))
    reset_collided_clock(db, device, boot)
    LOG.warning("Wearable boot identifier reused or its monotonic clock moved backwards")


def reset_collided_clock(db, device, boot):
    db.execute("""UPDATE segments SET
        recorded_start_wall=COALESCE(synced_wall,CASE WHEN time_source='synced' THEN recorded_start_wall END),
        time_offset_ms=NULL,
        time_source=CASE WHEN synced_wall IS NOT NULL OR time_source='synced' THEN 'synced' ELSE 'approximate' END
        WHERE device_id=? AND boot_id=?""", (device, boot))


def has_collision(db, device, boot):
    return bool(db.execute("SELECT 1 FROM boot_observations WHERE device_id=? AND boot_id=? AND collision=1",
                           (device, boot)).fetchone())


def observe_status(db, device, boot, wall_ms, boot_ms):
    previous = db.execute("SELECT last_status_ms FROM boot_observations WHERE device_id=? AND boot_id=?",
                          (device, boot)).fetchone()
    if previous and previous[0] is not None and boot_ms < previous[0]:
        mark_collision(db, device, boot)
    if has_collision(db, device, boot):
        return
    db.execute("""INSERT INTO boot_observations(device_id,boot_id,last_status_ms) VALUES (?,?,?)
        ON CONFLICT(device_id,boot_id) DO UPDATE SET last_status_ms=excluded.last_status_ms""",
               (device, boot, boot_ms))
    observe_offset(db, device, boot, wall_ms - boot_ms)


def observe_offset(db, device, boot, offset):
    last = db.execute("SELECT offset_ms FROM boot_clock WHERE device_id=? AND boot_id=?", (device, boot)).fetchone()
    if last and abs(last[0] - offset) > MAX_OFFSET_JUMP_MS:
        db.execute("UPDATE boot_clock SET rejected_offset_ms=? WHERE device_id=? AND boot_id=?",
                   (offset, device, boot))
        LOG.warning("Wearable boot clock adjustment exceeded the skew limit")
        return last[0]
    db.execute("""INSERT INTO boot_clock(device_id,boot_id,offset_ms) VALUES (?,?,?)
        ON CONFLICT(device_id,boot_id) DO UPDATE SET offset_ms=excluded.offset_ms""", (device, boot, offset))
    db.execute("""UPDATE segments SET
        recorded_start_wall=CASE WHEN time_source='synced' THEN COALESCE(synced_wall,recorded_start_wall)
                                 ELSE (boot_ms+?)/1000.0 END,time_offset_ms=?,
        time_source=CASE WHEN time_source='synced' THEN 'synced' ELSE 'backdated' END
        WHERE device_id=? AND boot_id=? AND boot_ms IS NOT NULL""", (offset, offset, device, boot))
    return offset


def captured_fields(db, meta, captured):
    if meta.boot_ms is not None:
        if has_collision(db, meta.device_id, meta.boot_id):
            return captured, "synced" if captured is not None else "approximate", None
        match = IDENTITY.fullmatch(meta.recording_id)
        if match:
            # Compare capture coordinates, rather than the speech-first arrival order.
            counter = match[2].zfill(20)
            inconsistent = db.execute("""SELECT 1 FROM segments WHERE device_id=? AND boot_id=?
                AND boot_ms IS NOT NULL AND (
                    ((substr(recording_id,-20),segment_seq) < (?,?) AND boot_ms>?) OR
                    ((substr(recording_id,-20),segment_seq) > (?,?) AND boot_ms<?))
                LIMIT 1""", (meta.device_id,meta.boot_id,counter,meta.segment_seq,meta.boot_ms,
                            counter,meta.segment_seq,meta.boot_ms)).fetchone()
            if inconsistent:
                mark_collision(db, meta.device_id, meta.boot_id)
                return captured, "synced" if captured is not None else "approximate", None
    measured = round(captured * 1000) - meta.boot_ms if captured is not None and meta.boot_ms is not None else None
    offset = None
    if meta.boot_ms is not None:
        row = db.execute("SELECT offset_ms FROM boot_clock WHERE device_id=? AND boot_id=?",
                         (meta.device_id, meta.boot_id)).fetchone()
        offset = row[0] if row else None
    if measured is not None and (offset is None or abs(measured-offset) > MAX_OFFSET_JUMP_MS):
        offset = observe_offset(db, meta.device_id, meta.boot_id, measured)
    if offset is not None:
        synced = measured is not None and abs(measured-offset)<=MAX_OFFSET_JUMP_MS
        return (meta.boot_ms + offset) / 1000, "synced" if synced else "backdated", offset
    return captured, "synced" if captured is not None else "approximate", None


def recorded_order(rows):
    """Interpolate undated boot positions per device without using upload timestamps."""
    dated = {}
    parsed = []
    for row in rows:
        match = IDENTITY.fullmatch(row["recording"])
        boot, number = (int(match[1], 16), int(match[2])) if match else (None, None)
        actual = row["recorded"]
        if actual is not None and boot is not None:
            anchors = dated.setdefault(row["device"], {})
            anchors[boot] = min(actual, anchors.get(boot, actual))
        parsed.append((row, boot, number, actual))
    order = []
    for row, boot, number, actual in parsed:
        approximate = actual
        if actual is None and boot is not None:
            anchors = dated.get(row["device"], {})
            earlier = max((key for key in anchors if key < boot), default=None)
            later = min((key for key in anchors if key > boot), default=None)
            if boot in anchors:
                approximate = anchors[boot]
            elif earlier is not None and later is not None:
                approximate = anchors[earlier] + (anchors[later] - anchors[earlier]) * (boot-earlier)/(later-earlier)
            elif earlier is not None:
                approximate = anchors[earlier] + boot-earlier
            elif later is not None:
                approximate = anchors[later] - (later-boot)
        order.append((row, boot, number, approximate))
    return sorted(order, key=lambda item: (item[3] if item[3] is not None else -1, item[0]["device"],
                                           item[1] or 0, item[2] or 0, item[0]["recording"]), reverse=True)
