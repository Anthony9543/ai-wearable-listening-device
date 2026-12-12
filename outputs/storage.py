"""Service-owned SQLite index and files, with a recording revision as the queue."""
from contextlib import closing, contextmanager
from ctypes import WinDLL, WinError, c_int, c_uint32, c_wchar_p
import json
import os
import msvcrt
from pathlib import Path
import sqlite3
import time
from datetime import datetime

from capture_time import captured_fields, reset_collided_clock
from battery import SCHEMA as BATTERY_SCHEMA
from protocol import Rejected, parse_metadata, sha256


SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    device_id TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    changed_at REAL NOT NULL,
    done_revision INTEGER NOT NULL DEFAULT 0,
    result_path TEXT,
    result_engine TEXT,
    retry_after REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    PRIMARY KEY (device_id, recording_id)
);
CREATE TABLE IF NOT EXISTS segments (
    device_id TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    segment_seq INTEGER NOT NULL,
    receipt_id TEXT NOT NULL UNIQUE,
    pcm_digest TEXT NOT NULL,
    metadata_digest TEXT NOT NULL,
    pcm_bytes INTEGER NOT NULL,
    complete INTEGER NOT NULL,
    ingested_at REAL,
    PRIMARY KEY (device_id, recording_id, segment_seq),
    FOREIGN KEY (device_id, recording_id) REFERENCES recordings(device_id, recording_id)
);
CREATE TABLE IF NOT EXISTS boot_clock (
    device_id TEXT NOT NULL, boot_id TEXT NOT NULL, offset_ms INTEGER NOT NULL,
    rejected_offset_ms INTEGER, PRIMARY KEY(device_id,boot_id)
);
CREATE TABLE IF NOT EXISTS boot_observations (
    device_id TEXT NOT NULL, boot_id TEXT NOT NULL, last_status_ms INTEGER,
    collision INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(device_id,boot_id)
);
CREATE TABLE IF NOT EXISTS segment_speech (
    receipt_id TEXT PRIMARY KEY REFERENCES segments(receipt_id),
    speech_seconds REAL, speech_ratio REAL, speech_spans TEXT NOT NULL,
    vad_engine TEXT NOT NULL, vad_version TEXT NOT NULL, vad_decision TEXT NOT NULL,
    utterances TEXT NOT NULL, language TEXT
);
CREATE TABLE IF NOT EXISTS analysis_cache_control (id INTEGER PRIMARY KEY CHECK(id=1));
CREATE TABLE IF NOT EXISTS segment_speech_preview (
    receipt_id TEXT PRIMARY KEY REFERENCES segments(receipt_id),
    speech_seconds REAL, speech_ratio REAL, speech_spans TEXT NOT NULL,
    vad_engine TEXT NOT NULL, vad_version TEXT NOT NULL, vad_decision TEXT NOT NULL,
    utterances TEXT NOT NULL, language TEXT
);
CREATE TABLE IF NOT EXISTS device_status (
    device_id TEXT PRIMARY KEY, sent_ms INTEGER NOT NULL, seen_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dock_boundaries (
    device_id TEXT NOT NULL, dock_id TEXT NOT NULL, started_ms INTEGER NOT NULL,
    PRIMARY KEY(device_id,dock_id)
);
CREATE INDEX IF NOT EXISTS dock_boundary_order ON dock_boundaries(device_id,started_ms);
CREATE TABLE IF NOT EXISTS dock_boundary_ambiguities (
    device_id TEXT NOT NULL, boot_id TEXT NOT NULL, observed_ms INTEGER NOT NULL,
    PRIMARY KEY(device_id,boot_id)
);
CREATE TABLE IF NOT EXISTS device_settings (
    device_id TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(device_id, revision)
);
CREATE TABLE IF NOT EXISTS failures (
    id INTEGER PRIMARY KEY, happened REAL NOT NULL, device_id TEXT, code TEXT NOT NULL, source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_control (
    id INTEGER PRIMARY KEY CHECK(id = 1), paused INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO worker_control(id) VALUES (1);
CREATE TABLE IF NOT EXISTS deleted_recordings (
    device_id TEXT NOT NULL, recording_id TEXT NOT NULL,
    purged INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(device_id, recording_id)
);
CREATE TABLE IF NOT EXISTS pruned_audio (
    device_id TEXT NOT NULL, recording_id TEXT NOT NULL, purged INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(device_id, recording_id)
);
CREATE TABLE IF NOT EXISTS privacy_windows (
    device_id TEXT NOT NULL, starts REAL NOT NULL, ends REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dashboard_policy (
    id INTEGER PRIMARY KEY CHECK(id=1), retention_days INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO dashboard_policy(id) VALUES (1);
CREATE TABLE IF NOT EXISTS recording_annotations (
    device_id TEXT NOT NULL, recording_id TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(device_id,recording_id)
);
CREATE TABLE IF NOT EXISTS moment_reviews (
    device_id TEXT NOT NULL, recording_id TEXT NOT NULL, moment_id TEXT NOT NULL, state TEXT NOT NULL,
    PRIMARY KEY(device_id, recording_id, moment_id)
);
"""


def sync_file(handle):
    handle.flush()
    os.fsync(handle.fileno())


def publish(source, destination):
    # Same-directory, write-through Windows rename with replacement.
    move = WinDLL("kernel32", use_last_error=True).MoveFileExW
    move.argtypes = (c_wchar_p, c_wchar_p, c_uint32)
    move.restype = c_int
    if not move(str(source), str(destination), 0x01 | 0x08):
        raise WinError()


def durable_write(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(data)
        sync_file(handle)
    publish(temporary, path)


def stable_id(*parts):
    return sha256(json.dumps(parts, separators=(",", ":")).encode("ascii"))


def confirmed_speaker_rows(db, device, excluded):
    return db.execute("""SELECT r.recording_id,r.result_path,a.payload
        FROM recording_annotations a JOIN recordings r USING(device_id,recording_id)
        WHERE r.device_id=? AND r.recording_id<>? AND r.revision=r.done_revision
          AND r.result_engine='faster-whisper' AND (
              json_array_length(a.payload,'$.anthony_passages')>0 OR
              json_array_length(a.payload,'$.not_anthony_passages')>0)
          AND NOT EXISTS (SELECT 1 FROM deleted_recordings d WHERE d.device_id=r.device_id
                          AND d.recording_id=r.recording_id)
          AND NOT EXISTS (SELECT 1 FROM pruned_audio p WHERE p.device_id=r.device_id
                          AND p.recording_id=r.recording_id)
        ORDER BY r.changed_at DESC,r.recording_id LIMIT 24""", (device, excluded)).fetchall()


def speaker_passages(payload):
    return tuple(
        (kind, sorted((p["start_s"], p["end_s"], p["text"]) for p in payload.get(kind, ())))
        for kind in ("anthony_passages", "not_anthony_passages")
    )


def speaker_feedback_hash(rows):
    return stable_id('confirmation-windows-v3', *sorted(
        (recording, artifact, speaker_passages(json.loads(payload))) for recording, artifact, payload in rows
    ))


@contextmanager
def file_lock(path):
    with path.open("a+b") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class Store:
    def __init__(self, path):
        self.root = Path(path).resolve()
        self.segments = self.root / "segments"
        self.segments.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "intake.sqlite3"
        deadline = time.monotonic() + 10
        while True:
            try:
                self.initialize()
                break
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def initialize(self):
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            old_fields = {row["name"] for row in connection.execute("PRAGMA table_info(segments)")}
            connection.executescript(SCHEMA + BATTERY_SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("INSERT OR IGNORE INTO analysis_cache_control VALUES(1)").rowcount:
                # PR #7 did not record the origin of a cached result.
                if "speech_score" in old_fields:
                    connection.execute("DELETE FROM segment_speech")
            segment_fields = {row["name"] for row in connection.execute("PRAGMA table_info(segments)")}
            clock_migration = "recorded_start_wall" not in segment_fields
            wall_migration = "synced_wall" not in segment_fields
            score_migration = "speech_score" not in segment_fields
            for table, field, definition in (
                ("segments", "ingested_at", "REAL"),
                ("segments", "recording_end_seq", "INTEGER"),
                ("segments", "boot_id", "TEXT"),
                ("segments", "speech_score", "INTEGER"),
                ("segments", "synced_wall", "REAL"),
                ("segments", "boot_ms", "INTEGER"),
                ("segments", "recorded_start_wall", "REAL"),
                ("segments", "time_source", "TEXT NOT NULL DEFAULT 'approximate'"),
                ("segments", "time_offset_ms", "INTEGER"),
                ("segments", "decoded_pcm_digest", "TEXT"),
                ("recordings", "work_epoch", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if field not in {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {field} {definition}")
                    if field == "ingested_at":
                        existing = connection.execute("SELECT receipt_id FROM segments").fetchall()
                        for row in existing:
                            try:
                                uploaded_at = (self.segments / (row["receipt_id"] + ".json")).stat().st_mtime
                            except OSError:
                                continue
                            connection.execute("UPDATE segments SET ingested_at=? WHERE receipt_id=?",
                                               (uploaded_at, row["receipt_id"]))

            connection.execute("""CREATE INDEX IF NOT EXISTS segments_boot_order
                ON segments(device_id,boot_id,recording_id,segment_seq)""")
            if clock_migration or score_migration or wall_migration:
                for row in connection.execute("SELECT receipt_id FROM segments").fetchall():
                    try:
                        meta = parse_metadata((self.segments / (row["receipt_id"] + ".json")).read_bytes())
                    except (OSError, Rejected):
                        continue
                    if score_migration:
                        connection.execute("""UPDATE segments SET speech_score=?,
                            decoded_pcm_digest=CASE WHEN ?='ima_adpcm' THEN decoded_pcm_digest ELSE pcm_digest END
                            WHERE receipt_id=?""", (meta.speech_score, meta.codec, row["receipt_id"]))
                    captured = datetime.fromisoformat(meta.start_time).timestamp() if meta.time_confidence == "synced" else None
                    if wall_migration and captured is not None:
                        connection.execute("UPDATE segments SET synced_wall=? WHERE receipt_id=?",(captured,row["receipt_id"]))
                    if clock_migration:
                        wall, source, offset = captured_fields(connection, meta, captured)
                        connection.execute("""UPDATE segments SET boot_id=?,boot_ms=?,recorded_start_wall=?,
                            time_source=?,time_offset_ms=? WHERE receipt_id=?""",
                            (meta.boot_id, meta.boot_ms, wall, source, offset, row["receipt_id"]))
                if wall_migration:
                    for device, boot in connection.execute(
                        "SELECT device_id,boot_id FROM boot_observations WHERE collision=1"
                    ).fetchall():
                        reset_collided_clock(connection, device, boot)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db, timeout=10)) as connection:
            connection.execute("PRAGMA secure_delete=ON")
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
            with connection:
                yield connection

    def put(self, metadata, raw, audio, *, wire_bytes=None):
        recording = (metadata.device_id, metadata.recording_id)
        key = (*recording, metadata.segment_seq)
        receipt = stable_id(*key)
        optional = {"settings_revision", "segment_seconds", "dropped_samples", "battery_mv", "speech_score", "recording_end_seq", "codec", "boot_ms"}
        canonical = json.dumps(metadata.model_dump(exclude={key for key in optional if getattr(metadata, key) is None}),
                               sort_keys=True, separators=(",", ":"))
        metadata_digest = sha256(canonical.encode("ascii"))
        pcm_path = self.segments / f"{receipt}.pcm"
        json_path = self.segments / f"{receipt}.json"
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            synced_at = datetime.fromisoformat(metadata.start_time).timestamp() if (
                metadata.time_confidence == "synced" and metadata.start_time) else None
            if synced_at is not None and connection.execute(
                "SELECT 1 FROM privacy_windows WHERE device_id=? AND starts<? AND ends>=?",
                (key[0], synced_at + len(audio) / 32000, synced_at),
            ).fetchone():
                connection.execute("INSERT OR IGNORE INTO deleted_recordings(device_id,recording_id) VALUES (?,?)", recording)
            if connection.execute(
                """SELECT 1 FROM deleted_recordings WHERE device_id=? AND recording_id=?
                   UNION ALL SELECT 1 FROM pruned_audio WHERE device_id=? AND recording_id=?""", (*recording,*recording)
            ).fetchone():
                return {"status": "deleted", "device_id": key[0], "recording_id": key[1],
                        "segment_seq": key[2], "sha256": metadata.sha256,
                        "error": {"code": "RECORDING_DELETED", "message": "Recording deleted on the PC"}}
            prior = connection.execute(
                """SELECT pcm_digest, metadata_digest FROM segments
                   WHERE device_id = ? AND recording_id = ? AND segment_seq = ?""", key
            ).fetchone()
            if prior:
                if tuple(prior) != (metadata.sha256, metadata_digest):
                    raise Rejected(409, "SEGMENT_CONFLICT", "The segment key already has different content")
                if not (pcm_path.is_file() and json_path.is_file()):
                    raise Rejected(503, "STORAGE_UNAVAILABLE", "The indexed files are unavailable")
            else:
                wrong_seal = connection.execute(
                    """SELECT 1 FROM segments WHERE device_id=? AND recording_id=?
                       AND recording_end_seq IS NOT ? LIMIT 1""", (*recording, metadata.recording_end_seq),
                ).fetchone()
                if wrong_seal:
                    raise Rejected(409, "RECORDING_SEAL_CONFLICT", "Recording chunks disagree on the last sequence")
                boundary = connection.execute(
                    """SELECT 1 FROM segments
                       WHERE device_id = ? AND recording_id = ? AND
                         ((complete = 0 AND segment_seq < ?) OR
                          (? = 0 AND segment_seq > ?))
                       LIMIT 1""", (*key, metadata.complete, metadata.segment_seq)
                ).fetchone()
                if boundary:
                    raise Rejected(409, "FINAL_SEGMENT_CONFLICT", "A truncated segment must be last")
                # A process interruption before commit can leave unindexed files.
                # On retry the same key replaces its files before inserting the row.
                durable_write(pcm_path, audio)
                durable_write(json_path, raw)
                connection.execute(
                    """INSERT INTO recordings(device_id, recording_id, revision, changed_at)
                       VALUES (?, ?, 1, ?)
                       ON CONFLICT(device_id, recording_id) DO UPDATE SET
                         revision = revision + 1, changed_at = excluded.changed_at,
                         retry_after = 0, last_error = NULL""", (*recording, time.time())
                )
                wall, source, offset = captured_fields(connection, metadata, synced_at)
                connection.execute(
                    """INSERT INTO segments(device_id, recording_id, segment_seq, receipt_id, pcm_digest,
                       metadata_digest, pcm_bytes, complete, ingested_at, recording_end_seq,boot_id,boot_ms,recorded_start_wall,time_source,time_offset_ms,decoded_pcm_digest,speech_score,synced_wall)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*key, receipt, metadata.sha256, metadata_digest, len(audio), metadata.complete, time.time(), metadata.recording_end_seq,
                     metadata.boot_id, metadata.boot_ms, wall, source, offset, sha256(audio),metadata.speech_score,synced_at)
                )
        return {
            "status": "stored", "receipt_id": receipt, "device_id": metadata.device_id,
            "recording_id": metadata.recording_id, "segment_seq": metadata.segment_seq,
            "sha256": metadata.sha256, "pcm_bytes": len(audio),
            **({"wire_bytes": wire_bytes} if wire_bytes is not None else {}),
        }

