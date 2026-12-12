"""Loopback web UI for the service-owned wearable data."""
import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from datetime import date, datetime, timedelta
from functools import lru_cache
import json
import logging
import re
import sqlite3
import time
import ssl
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
import uvicorn

from capture_time import recorded_order
from device_control import SettingsPatch, TX_VALUES, latest
from protocol import FULL_BYTES, Identifier, Offset, RATE, Rejected, SAMPLE_BYTES
from storage import Store, confirmed_speaker_rows, file_lock, speaker_feedback_hash, speaker_passages, stable_id
from battery import day_samples
from dashboard_review import alerts, retention
from speaker_passages import passage_matches, restore_passages
from dashboard_day import CONVERSATION_GAP_SECONDS, approvals_for_day, describe_event, first_phrase, group_conversations, pending_proposals
from review_inbox import Decision, ManualRange, decide, digest, list_inbox, purge_sources, queue_range
from hermes_handoff import LocalAdapter, set_paused as pause_handoff, sync as sync_handoff

ASSETS = Path(__file__).resolve().parent / "dashboard-ui"
MAX_SEGMENT_SECONDS = FULL_BYTES / (RATE * SAMPLE_BYTES)


def worker_state(store, paused):
    path = store.root / "worker.lock"
    online = False
    try:
        if not path.exists() or path.stat().st_size == 0:
            # Windows refuses a byte read/write while another process owns the
            # exclusive byte-range lock. The marker makes an EOF probe useful.
            with path.open("ab", buffering=0) as handle:
                handle.write(b"\0")
        with path.open("rb", buffering=0) as handle:
            handle.read(1)
    except PermissionError:
        online = True
    except OSError:
        pass
    return {"state": "paused" if paused else "running" if online else "offline",
            "online": online, "paused": paused}


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=8192)
def cached_sidecar(path, modified_ns):
    return read_json(path)


def sidecar(path):
    try:
        return cached_sidecar(path, path.stat().st_mtime_ns)
    except OSError:
        return {}


def capture_warnings(store, db, device, recording):
    warnings = []
    for seq, receipt in db.execute(
        "SELECT segment_seq,receipt_id FROM segments WHERE device_id=? AND recording_id=? ORDER BY segment_seq",
        (device, recording),
    ):
        meta = sidecar(store.segments / f"{receipt}.json")
        if not meta:
            continue
        length = meta.get("segment_seconds")
        if length is None:
            settings = latest(db, device, meta.get("settings_revision") or 0)
            length = settings["segment_seconds"] if settings else None
        dropped = meta.get("dropped_samples") or 0
        if dropped > 0 or (length is not None and length != 60):
            warnings.append({"segment_seq": seq, "segment_seconds": length, "dropped_samples": dropped})
    return warnings


def local_bounds(day):
    return (datetime.combine(day, datetime.min.time()).timestamp(),
            datetime.combine(day + timedelta(days=1), datetime.min.time()).timestamp())


class DayIndex:
    """Disposable, indexed projection of committed intake sidecars."""
    def __init__(self, store):
        self.store = store
        self.path = store.root / "dashboard-days.sqlite3"
        self.lock = Lock()
        self.order_version = None
        self.orders = {}
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS span (
                    source_id INTEGER PRIMARY KEY, device TEXT, recording TEXT, seq INTEGER,
                    seconds REAL, captured REAL, fallback REAL, marks TEXT, mv INTEGER,
                    start REAL, end REAL, offset REAL);
                CREATE INDEX IF NOT EXISTS span_day ON span(device,start);
                CREATE INDEX IF NOT EXISTS span_record ON span(device,recording,seq);
                CREATE TABLE IF NOT EXISTS session (
                    device TEXT, recording TEXT, started REAL, seconds REAL, trusted INTEGER,
                    PRIMARY KEY(device,recording));
                CREATE INDEX IF NOT EXISTS session_device_time ON session(device,started DESC,recording);
                CREATE INDEX IF NOT EXISTS session_time ON session(started DESC,device,recording);
                CREATE TABLE IF NOT EXISTS checkpoint (
                    id INTEGER PRIMARY KEY CHECK(id=1), inode TEXT, source_id INTEGER);
                CREATE TABLE IF NOT EXISTS retry (source_id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS order_version (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER);
                INSERT OR IGNORE INTO order_version VALUES(1,0);
                DROP TABLE IF EXISTS identity;
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=15, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA main.secure_delete=ON")
            db.execute("ATTACH DATABASE ? AS intake", (self.store.db.as_uri()+"?mode=ro",))
            with db:
                yield db

    def ensure(self):
        with self.lock, self.connect() as db:
            db.execute("BEGIN")
            stat = self.store.db.stat()
            identity = f"{stat.st_dev}:{stat.st_ino}"
            found = db.execute("SELECT inode,source_id FROM checkpoint WHERE id=1").fetchone()
            head = db.execute("SELECT COALESCE(MAX(rowid),0) FROM intake.segments").fetchone()[0]
            current = found and found["inode"] == identity and found["source_id"] <= head
            if not current:
                db.execute("DELETE FROM span")
                db.execute("DELETE FROM session")
                db.execute("DELETE FROM retry")
            after = found["source_id"] if current else 0
            fields = """SELECT s.rowid AS source_id,s.device_id,s.recording_id,s.segment_seq,
                s.receipt_id,s.pcm_bytes,s.ingested_at,s.recorded_start_wall,r.changed_at FROM intake.segments s
                JOIN intake.recordings r USING(device_id,recording_id)"""
            active = """NOT EXISTS(SELECT 1 FROM intake.deleted_recordings d
                WHERE d.device_id=s.device_id AND d.recording_id=s.recording_id)"""
            rows = db.execute(fields+" WHERE s.rowid>? AND "+active,(after,)).fetchall()
            rows.extend(db.execute(fields+" JOIN retry q ON q.source_id=s.rowid WHERE "+active))
            rows.extend(db.execute(fields+" JOIN span old ON old.source_id=s.rowid WHERE s.rowid<=? "
                                   "AND s.boot_ms IS NOT NULL AND s.recorded_start_wall IS NOT old.captured "
                                   "AND "+active,(after,)))
            changed = set()
            values = []
            pending = []
            for row in rows:
                meta = read_json(self.store.segments / (row["receipt_id"]+".json"))
                if not isinstance(meta,dict) or "time_confidence" not in meta or "bookmarks" not in meta:
                    pending.append((row["source_id"],))
                    continue
                captured = row['recorded_start_wall']
                if captured is None and meta.get("boot_ms") is None and meta.get("time_confidence") == "synced" and meta.get("start_time"):
                    try:
                        captured = datetime.fromisoformat(meta["start_time"]).timestamp()
                    except ValueError:
                        pass
                changed.add((row["device_id"],row["recording_id"]))
                values.append((row["source_id"],row["device_id"],row["recording_id"],row["segment_seq"],
                               row["pcm_bytes"]/(RATE*SAMPLE_BYTES),captured,row["ingested_at"] or row["changed_at"],
                               json.dumps(meta.get("bookmarks",[])),meta.get("battery_mv")))
            db.executemany("INSERT OR REPLACE INTO span VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)",values)
            db.executemany("DELETE FROM retry WHERE source_id=?",((value[0],) for value in values))
            db.executemany("INSERT OR IGNORE INTO retry VALUES (?)",pending)
            if not current or after != head:
                db.execute("INSERT OR REPLACE INTO checkpoint VALUES (1,?,?)",(identity,head))
            for key in changed:
                self.reflow(db,key)
            if changed or not current:
                db.execute("UPDATE order_version SET version=version+1 WHERE id=1")
            self.prune_deleted(db)

    @staticmethod
    def prune_deleted(db):
        deleted = "SELECT device_id,recording_id FROM intake.deleted_recordings"
        db.execute("DELETE FROM span WHERE (device,recording) IN ("+deleted+")")
        if db.execute("DELETE FROM session WHERE (device,recording) IN ("+deleted+")").rowcount:
            db.execute("UPDATE order_version SET version=version+1 WHERE id=1")
        db.execute("""DELETE FROM retry WHERE EXISTS (
            SELECT 1 FROM intake.segments s JOIN intake.deleted_recordings d USING(device_id,recording_id)
            WHERE s.rowid=retry.source_id)""")

    def forget_deleted(self):
        with self.lock, self.connect() as db:
            self.prune_deleted(db)

    def privacy_candidates(self, device, start, end):
        self.ensure()
        with self.lock, self.connect() as db:
            head = db.execute("SELECT source_id FROM checkpoint WHERE id=1").fetchone()[0]
            if db.execute("""SELECT 1 FROM retry q JOIN intake.segments s ON s.rowid=q.source_id
                          WHERE s.device_id=? LIMIT 1""",(device,)).fetchone():
                raise Rejected(503,"SIDECAR_UNAVAILABLE","Segment metadata is unavailable. Retry the privacy delete once it can be read.")
            keys = db.execute("""SELECT DISTINCT recording FROM span
                WHERE device=? AND start>=? AND start<=? AND end>?
                  AND NOT EXISTS(SELECT 1 FROM intake.deleted_recordings d
                      WHERE d.device_id=span.device AND d.recording_id=span.recording)""",
                (device,start-MAX_SEGMENT_SECONDS,end,start)).fetchall()
        return head,[row["recording"] for row in keys]

    @staticmethod
    def reflow(db, key):
        offset, anchor = 0, None
        starts, trusted, projected = [], [], []
        for span in db.execute("SELECT * FROM span WHERE device=? AND recording=? ORDER BY seq",key):
            captured = span["captured"]
            start = captured if captured is not None else (anchor+offset if anchor is not None else span["fallback"])
            anchor = start-offset
            starts.append(start)
            if captured is not None:
                trusted.append(captured)
            projected.append((start,start+span["seconds"],offset,span["source_id"]))
            offset += span["seconds"]
        db.executemany("UPDATE span SET start=?,end=?,offset=? WHERE source_id=?",projected)
        db.execute("INSERT OR REPLACE INTO session VALUES (?,?,?,?,?)",
                   (*key,min(trusted or starts),offset,int(bool(trusted))))

    def battery(self, device):
        if not device:
            return []
        now = time.time()
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT start AS time,mv FROM span
                WHERE device=? AND start BETWEEN ? AND ? AND mv IS NOT NULL AND NOT EXISTS(
                SELECT 1 FROM intake.deleted_recordings d WHERE d.device_id=span.device AND d.recording_id=span.recording)
                ORDER BY start""",(device,now-86400,now))]

    def recording(self, db, row, limit=None, *, boot=None, number=None, timestamp=None, include_bookmarks=True):
        sql = "SELECT marks,offset FROM span WHERE device=? AND recording=? ORDER BY seq"
        bookmarks = [round(part["offset"]+mark/RATE,3)
                     for part in db.execute(sql,(row["device"],row["recording"]))
                     for mark in json.loads(part["marks"])] if include_bookmarks else []
        state = recording_state(row)
        speech, partial, speakers, title = None, False, [], None
        if state in ("faster-whisper","speech-preview") and row["result_path"]:
            result = sidecar(self.store.root / row["result_path"])
            partial = bool(result.get("partial"))
            utterances = result.get("utterances")
            note = json.loads(row["annotation"] or "{}")
            if isinstance(utterances, list):
                title = first_phrase(utterances)
                speakers = list(dict.fromkeys(span["speaker"] for span in transcript(
                    self.store,row,note.get("speakers",{}),note.get("anthony_passages",()),
                    note.get("not_anthony_passages",())) if span["text"].strip()))[:3]
            if isinstance(utterances, list):
                if any(any(c.isalnum() for c in span["text"]) for span in utterances):
                    speech = "words"
                elif result.get("no_speech"):
                    speech = "no_speech"
                else:
                    speech = "no_words"
        return {"device_id":row["device"],"recording_id":row["recording"],"timestamp":timestamp,
                "boot":boot,"recording_number":number,"speech":speech,"processing":state in ("queued", "stub"),"partial":partial,"speakers":speakers,"title":title,
                "upload_received":row["received"],"upload_expected":row["expected"],
                "time_uncertain":row["recorded"] is None,"seconds":row["seconds"],
                "bookmarks":bookmarks[:limit],"state":state,
                "playable":bool(row["done_revision"]==row["revision"] and row["result_path"] and row["audio_pruned"] is None),
                "tag":json.loads(row["annotation"] or "{}").get("tag",""),
                "error":row["last_error"],"pruned":row["audio_pruned"] is not None}

    recording_query = """SELECT s.*, r.revision,r.done_revision,r.result_path,r.result_engine,r.last_error,
                   p.purged AS audio_pruned,a.payload AS annotation,
                   CASE WHEN s.trusted THEN s.started END AS recorded,
                   (SELECT MAX(p.end) FROM span p WHERE p.device=s.device AND p.recording=s.recording
                    AND p.captured IS NOT NULL) AS recorded_end,
                   (SELECT COUNT(*) FROM intake.segments c WHERE c.device_id=s.device AND c.recording_id=s.recording) AS received,
                   (SELECT MAX(c.recording_end_seq)+1 FROM intake.segments c WHERE c.device_id=s.device AND c.recording_id=s.recording) AS expected
                   FROM session s
                   JOIN intake.recordings r ON r.device_id=s.device AND r.recording_id=s.recording
                   LEFT JOIN intake.pruned_audio p ON p.device_id=s.device AND p.recording_id=s.recording
                   LEFT JOIN intake.recording_annotations a ON a.device_id=s.device AND a.recording_id=s.recording
                   WHERE NOT EXISTS(SELECT 1 FROM intake.deleted_recordings d
                       WHERE d.device_id=s.device AND d.recording_id=s.recording)"""
    def conversations(self, device, needs_review, day):
        self.ensure()
        lower, upper = local_bounds(day)
        margin = CONVERSATION_GAP_SECONDS
        left, right = lower-margin, upper+margin
        overlap = """SELECT DISTINCT recording FROM span WHERE device=?
                     AND start>=? AND start<? AND end>?"""
        with self.connect() as db:
            ids = {row[0] for row in db.execute(overlap, (device,lower-MAX_SEGMENT_SECONDS,upper,lower))}
            if not ids:
                return [], ids
            # Extend only when an included conversation can continue across a
            # boundary. A chain spanning midnight retains its original sources.
            while True:
                candidates = """SELECT recording FROM session WHERE device=? AND started>=? AND started<?
                                UNION """ + overlap
                rows = db.execute(self.recording_query + " AND s.device=? AND s.recording IN (" + candidates + ")",
                                  (device,device,left,right,device,left-MAX_SEGMENT_SECONDS,right,left)).fetchall()
                recordings = []
                for rank, (row, _, _, _) in enumerate(recorded_order(rows)):
                    rec = self.recording(db, row, timestamp=row["recorded"], include_bookmarks=False)
                    rec["end"] = row["recorded_end"]
                    rec["order"] = rank
                    rec["needs_review"] = rec["recording_id"] in needs_review or rec["partial"] or rec["state"] == "failed"
                    recordings.append(rec)
                groups = [group for group in group_conversations(recordings)
                          if any(rec["recording_id"] in ids for rec in group["recordings"])]
                trusted = [group for group in groups if group["end"] is not None]
                extend_left = any(group["start"]-margin < left for group in trusted)
                extend_right = any(group["end"]+margin >= right for group in trusted)
                if not (extend_left or extend_right):
                    return groups, ids
                if extend_left:
                    left = min(group["start"] for group in trusted)-2*margin
                if extend_right:
                    right = max(group["end"] for group in trusted)+2*margin

    def page(self, device, page, size):
        self.ensure()
        query = self.recording_query
        args = ()
        if device is not None:
            query += " AND s.device=?"
            args = (device,)
        with self.lock, self.connect() as db:
            version = db.execute("SELECT version FROM order_version WHERE id=1").fetchone()[0]
            if version != self.order_version:
                self.orders.clear()
                self.order_version = version
            if device not in self.orders:
                order_query = """SELECT device,recording,CASE WHEN trusted THEN started END AS recorded
                    FROM session""" + (" WHERE device=?" if device is not None else "")
                self.orders[device] = [
                    ((row["device"],row["recording"]),boot,number,stamp)
                    for row,boot,number,stamp in recorded_order(db.execute(order_query,args))
                ]
            order = self.orders[device]
            lower, upper = (page-1)*size, page*size
            selection = order[lower:upper]
            if not selection:
                return [], False
            slots = ",".join("(?,?)" for _ in selection)
            keys = tuple(value for pair, *_ in selection for value in pair)
            rows = {(row["device"],row["recording"]):row for row in db.execute(
                query+f" AND (s.device,s.recording) IN (VALUES {slots})",(*args,*keys))}
            return [self.recording(db,rows[key],limit=40,boot=boot,number=number,timestamp=stamp)
                    for key,boot,number,stamp in selection if key in rows], len(order)>upper

    def day(self, device, day):
        self.ensure()
        lower, upper = local_bounds(day)
        query = """SELECT s.*,r.done_revision,r.revision,r.result_engine,r.last_error,r.result_path,a.payload
              FROM span s JOIN intake.recordings r ON r.device_id=s.device AND r.recording_id=s.recording
              LEFT JOIN intake.recording_annotations a ON a.device_id=s.device AND a.recording_id=s.recording
              WHERE s.device=? AND s.start>=? AND s.start<? AND s.end>? AND NOT EXISTS(
                  SELECT 1 FROM intake.deleted_recordings d WHERE d.device_id=s.device AND d.recording_id=s.recording)
              ORDER BY s.start,s.seq"""
        with self.connect() as db:
            rows = db.execute(query,(device,lower-MAX_SEGMENT_SECONDS,upper,lower)).fetchall()
        blocks, jobs, spans_by_record, totals = [], {}, {}, {"seconds":0,"bookmarks":0,"transcribed":0,"waiting":0,"stub":0}
        for row in rows:
            start,end=max(lower,row["start"]),min(upper,row["end"])
            state = recording_state(row)
            key = row["recording"]
            jobs[key] = state
            if key not in spans_by_record:
                note = json.loads(row["payload"] or "{}")
                spans_by_record[key] = transcript(self.store, row, note.get("speakers", {}), note.get("anthony_passages", ()), note.get("not_anthony_passages", ()))
            marks = [row["start"]+value/RATE for value in json.loads(row["marks"])
                     if lower <= row["start"]+value/RATE < upper]
            blocks.append({"recording":key,"seq":row["seq"],"start":start,"end":end,
                           "offset":row["offset"]+start-row["start"],"bookmarks":marks,
                           "state":state,"uncertain":row["captured"] is None})
            totals["seconds"] += end-start
            totals["bookmarks"] += len(marks)
        # Use the selected segment ranges to exclude speech from the same session
        # that belongs to a different day. De-duplicate crossing utterances.
        windows = defaultdict(list)
        for block in blocks:
            windows[block["recording"]].append((block["offset"],block["offset"]+block["end"]-block["start"]))
        people, topics = set(), Counter()
        ignored = {"about","after","again","could","going","really","there","their","these","think",
                   "those","today","would","which","should","where","while","right"}
        for key, speeches in spans_by_record.items():
            for speech in speeches:
                if any(speech["end_s"]>a and speech["start_s"]<b for a,b in windows[key]):
                    people.add(speech["speaker"])
                    topics.update(w for w in re.findall(r"\b[a-zA-Z]{5,}\b",speech["text"].lower()) if w not in ignored)
        speech_blocks = []
        for block in blocks:
            if block["uncertain"]:
                continue
            ranges = []
            for speech in spans_by_record[block["recording"]]:
                if not any(char.isalnum() for char in speech["text"]):
                    continue
                start = max(block["offset"], speech["start_s"])
                end = min(block["offset"] + block["end"] - block["start"], speech["end_s"])
                if end > start:
                    ranges.append((start, end))
            for start, end in sorted(ranges):
                shift = block["start"] - block["offset"]
                last = speech_blocks[-1] if speech_blocks else None
                if last and last["recording"] == block["recording"] and last["start"] <= start + shift <= last["end"]:
                    last["end"] = max(last["end"], end + shift)
                else:
                    speech_blocks.append({"recording": block["recording"], "start": start + shift,
                                          "end": end + shift, "offset": start})
        moment_sources = defaultdict(list)
        for block in blocks:
            if not block["uncertain"]:
                moment_sources[block["recording"]].append(block)
        recent_moments = []
        seen_moments = set()
        for row in reversed(rows):
            recording = row["recording"]
            if recording in seen_moments:
                continue
            seen_moments.add(recording)
            for moment in recording_moments(self.store, row):
                for block in moment_sources[recording]:
                    offset = moment["start_s"] - block["offset"]
                    if 0 <= offset < block["end"] - block["start"]:
                        recent_moments.append({**moment, "recording_id": recording,
                                               "source_time": block["start"] + offset})
                        break
        recent_moments.sort(key=lambda moment: moment["source_time"], reverse=True)
        totals["transcribed"] = sum(s=="faster-whisper" for s in jobs.values())
        totals["waiting"] = sum(s in ("queued","failed") for s in jobs.values())
        totals["stub"] = sum(s=="stub" for s in jobs.values())
        reviews = []
        current = {row["recording"]: (row["revision"], row["result_path"]) for row in rows
                   if row["revision"] == row["done_revision"]}
        review_db = self.store.root / "after-dock.sqlite3"
        if review_db.is_file() and current:
            try:
                with closing(sqlite3.connect(review_db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    for recording, revision, artifact, payload in db.execute(
                            "SELECT recording,revision,artifact,payload FROM reviews WHERE device=?", (device,)):
                        if current.get(recording) == (revision, artifact):
                            reviews.append({"recording": recording, **json.loads(payload)})
            except (sqlite3.Error, ValueError):
                pass
        return {"day":day.isoformat(),"start":lower,"end":upper,"blocks":blocks,"totals":totals,
                "speech_blocks":speech_blocks,"moments":recent_moments[:3],"moment_count":len(recent_moments),
                "summary":{"people":sorted(people),"topics":[w for w,_ in sorted(topics.items(), key=lambda x:(-x[1],x[0]))[:6]],
                           "reviews":reviews}}


def recording_state(row):
    if row["last_error"]:
        return "failed"
    return (row["result_engine"] or "queued") if row["done_revision"]==row["revision"] else "queued"


class DashboardStatus:
    """Cache disk accounting and a fixed, read-only intake health probe."""
    def __init__(self, store, intake_url, intake_ca):
        self.store = store
        self.url = intake_url
        parsed = urlsplit(intake_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            raise ValueError("Intake health URL must be an HTTP(S) address")
        context = ssl.create_default_context(cafile=str(intake_ca) if intake_ca else None)
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
        self.lock = Lock()
        self.checked = float("-inf")
        self.disk_checked = float("-inf")
        self.available = False
        self.used = 0

    def snapshot(self, device):
        with self.lock:
            now = time.monotonic()
            if now - self.checked >= 15:
                self.checked = now
                try:
                    with self.opener.open(self.url, timeout=1.5) as reply:
                        self.available = json.loads(reply.read(1024)).get("status") == "up"
                except (OSError, ValueError, AttributeError):
                    self.available = False
            if now - self.disk_checked >= 900:
                self.disk_checked = now
                self.used = 0
                roots = (self.store.segments, self.store.root / "processed")
                candidates = [self.store.db, self.store.db.with_name(self.store.db.name+"-wal")]
                for root in roots:
                    if not root.is_symlink():
                        candidates.extend(root.rglob("*"))
                for path in candidates:
                    try:
                        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(self.store.root):
                            self.used += path.stat().st_size
                    except OSError:
                        continue
        with self.store.connect() as db:
            row = db.execute("SELECT seen_at,payload FROM device_status WHERE device_id=?", (device,)).fetchone()
            last_upload = db.execute("SELECT MAX(ingested_at) FROM segments WHERE device_id=?", (device,)).fetchone()[0]
            event_rows = db.execute("""SELECT happened,device_id,code,source FROM failures
                WHERE device_id=? OR device_id IS NULL ORDER BY id DESC LIMIT 12""", (device,)).fetchall()
            report = json.loads(row["payload"]) if row else None
            events = [describe_event(dict(event), report, row["seen_at"] if row else None, last_upload)
                      for event in event_rows]
            paused = bool(db.execute("SELECT paused FROM worker_control WHERE id=1").fetchone()[0])
            pending, _ = pending_proposals(self.store.root, db, device) if device else ([], False)
        versions = []
        for name in ("after-dock.sqlite3", "after-dock.sqlite3-wal"):
            with suppress(OSError):
                stat = (self.store.root / name).stat()
                versions.append(f"{stat.st_mtime_ns}:{stat.st_size}")
        review_version = "/".join(versions) or None
        return {"intake_up":self.available, "storage_bytes":self.used, "review_version":review_version,
                "device":json.loads(row["payload"]) if row else None, "seen_at":row["seen_at"] if row else last_upload,
                "last_upload":last_upload, "worker":worker_state(self.store,paused),
                "pending_approvals": len(pending), "events": events}


class SaveSettings(SettingsPatch):
    segment_seconds: int = Field(ge=15, le=300)
    expected_revision: Offset


class ConfirmDelete(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: Identifier


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


class ConfirmedPassage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=1000)


class PassageFeedback(ConfirmedPassage):
    confirmed: bool = True
    negative: bool = False


class ReviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tag: str = Field(pattern=r"^(|Car|Class|Music)$")
    speakers: dict[str, str] = Field(max_length=64)
    anthony_passages: list[ConfirmedPassage] | None = Field(default=None, max_length=100)


class Retention(BaseModel):
    retention_days: int = Field(ge=0, le=3650)


class MomentReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["pending", "kept", "dismissed"]


class RecentDelete(BaseModel):
    minutes: int
    confirm: bool


class PendingItem(BaseModel):
    id: str = Field(max_length=80)
    title: str = Field(max_length=250)
    state: str = Field(pattern=r"^(pending|held)$")


class PendingSnapshot(BaseModel):
    items: list[PendingItem] = Field(max_length=20)


def transcript(store, row, names, anthony_passages=(), not_anthony_passages=()):
    if not row["result_path"]:
        return []
    artifact = store.root / row["result_path"]
    spans = []
    contents = sidecar(artifact)
    provisional = row["result_engine"] == "speech-preview" or bool(contents.get("provisional"))
    fallback = "Unknown" if provisional else "Speaker 1"
    utterances = contents.get("utterances", [])
    if provisional:
        anthony_passages, not_anthony_passages = (), ()
    else:
        utterances = restore_passages(utterances, (*anthony_passages, *not_anthony_passages))
    for span in utterances:
        key = span.get("speaker") or fallback
        item = {"id": key, "speaker": names.get(key, key),
                "start_s": span["start_s"], "end_s": span["end_s"], "text": span["text"]}
        if "speaker_score" in span:
            item.update(speaker_score=span["speaker_score"], is_anthony=key == "Anthony")
        if any(passage_matches(span, passage) for passage in anthony_passages):
            item.update(id="Anthony", speaker="Anthony", speaker_score=None,
                        is_anthony=True, speaker_source="owner_confirmed")
        if any(passage_matches(span, passage) for passage in not_anthony_passages):
            turns = [turn for turn in contents.get("speaker_turns", ())
                     if turn["start_s"] < span["end_s"] and turn["end_s"] > span["start_s"]]
            others = {turn["speaker"] for turn in turns if turn.get("speaker","").startswith("Other")}
            label = next(iter(others)) if len(others)==1 else key if key.startswith("Other") else "Other speaker"
            item.update(id=label, speaker=label, speaker_score=None, is_anthony=False, speaker_source="owner_negative")
        spans.append(item)
    return spans


def active_recording(connection, device, recording):
    return connection.execute(
        """SELECT * FROM recordings r WHERE device_id=? AND recording_id=?
           AND NOT EXISTS (SELECT 1 FROM deleted_recordings d WHERE d.device_id=r.device_id
           AND d.recording_id=r.recording_id)""", (device, recording)
    ).fetchone()


def recording_moments(store, row):
    if row["result_engine"] != "faster-whisper" or not row["result_path"] or row["revision"] != row["done_revision"]:
        return []
    candidates = sidecar(store.root / row["result_path"]).get("moments", [])
    return [moment for moment in candidates if "id" in moment and "rules" in moment]


def purge_recording(store, device, recording):
    try:
        with file_lock(store.root / "recording-edit.lock"):
            key = (device, recording)
            with store.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT 1 FROM recordings WHERE device_id=? AND recording_id=?", key).fetchone()
                if not row and not connection.execute(
                    "SELECT 1 FROM deleted_recordings WHERE device_id=? AND recording_id=?", key
                ).fetchone():
                    raise Rejected(404, "RECORDING_NOT_FOUND", "Recording not found")
                receipts = connection.execute("SELECT receipt_id FROM segments WHERE device_id=? AND recording_id=?", key).fetchall()
                connection.execute("INSERT OR IGNORE INTO deleted_recordings(device_id,recording_id) VALUES (?,?)", key)
                connection.execute("DELETE FROM recording_annotations WHERE device_id=? AND recording_id=?", key)
                connection.execute("DELETE FROM moment_reviews WHERE device_id=? AND recording_id=?", key)
                for table in ("segment_speech","segment_speech_preview"):
                    connection.execute(f"""DELETE FROM {table} WHERE receipt_id IN
                        (SELECT receipt_id FROM segments WHERE device_id=? AND recording_id=?)""", key)
            try:
                purge_sources(store.root, device, recording)
                for receipt in receipts:
                    for suffix in (".pcm", ".json", ".pcm.tmp", ".json.tmp"):
                        (store.segments / (receipt["receipt_id"] + suffix)).unlink(missing_ok=True)
                root = store.root / "processed"
                folder = root / stable_id(*key)
                if folder.exists():
                    if folder.resolve().parent != root.resolve() or folder.is_symlink():
                        raise OSError("Unsafe processed path")
                    for child in folder.iterdir():
                        child.unlink()
                    folder.rmdir()
            except (OSError, sqlite3.Error) as exc:
                raise Rejected(503, "PURGE_PENDING", "Recording hidden. Retry file removal from Sync.") from exc
            with store.connect() as connection:
                connection.execute("UPDATE deleted_recordings SET purged=1 WHERE device_id=? AND recording_id=?", key)
    except OSError as exc:
        raise Rejected(409, "WORKER_BUSY", "Pause the worker and retry after it finishes its current job") from exc


def create_app(data_dir, port=8766, intake_url="http://127.0.0.1:8765/healthz", intake_ca=None,
               remote_origin=None, hermes_adapter=None):
    store = Store(data_dir)
    status = DashboardStatus(store,intake_url,intake_ca)
    day_index = DayIndex(store)

    def maintain_handoff():
        if remote_origin and (store.root / "after-dock.sqlite3").is_file():
            with store.connect() as source:
                sync_handoff(store.root, source, remote_origin, hermes_adapter)

    @asynccontextmanager
    async def lifespan(_app):
        async def maintain():
            while True:
                await asyncio.to_thread(retention, store, lambda data, d, r: purge_recording(data, d, r))
                await asyncio.sleep(60)
        async def handoff():
            while True:
                try:
                    await asyncio.to_thread(maintain_handoff)
                except (OSError, sqlite3.Error, ValueError):
                    logging.getLogger(__name__).warning("Local task handoff will retry")
                await asyncio.sleep(15)
        task = asyncio.create_task(maintain())
        handoff_task = asyncio.create_task(handoff())
        try:
            yield
        finally:
            task.cancel()
            handoff_task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            with suppress(asyncio.CancelledError):
                await handoff_task

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    hosts = {host: f"http://{host}" for host in (f"127.0.0.1:{port}", f"localhost:{port}")}
    if remote_origin:
        remote = urlsplit(remote_origin)
        if (remote.scheme != "https" or not remote.hostname or remote.username is not None or
                remote_origin != f"https://{remote.netloc}"):
            raise ValueError("Remote dashboard origin must be an exact HTTPS origin")
        hosts[remote.netloc] = remote_origin
    hermes_origins = {"http://localhost:9123", "http://127.0.0.1:9123"}
    pending_snapshot = None

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host")
        if host not in hosts:
            return JSONResponse({"error": {"message": "Use the local dashboard address"}}, 403)
        if request.url.path == "/api/hermes/pending":
            origin = request.headers.get("origin")
            if origin not in hermes_origins:
                return JSONResponse({"error":{"message":"Local Hermes origin required"}},403)
            headers = {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                       "Access-Control-Allow-Methods": "POST",
                       "Access-Control-Allow-Headers": "Content-Type, X-Wearable-Hermes"}
            if request.method == "OPTIONS":
                return JSONResponse({}, headers=headers)
            if request.method != "POST" or request.headers.get("x-wearable-hermes") != "1":
                return JSONResponse({"error":{"message":"Local Hermes request required"}},403,headers=headers)
            response = await call_next(request)
            response.headers.update(headers)
            return response
        if request.method not in ("GET", "HEAD") and (
            request.headers.get("origin") != hosts[host] or
            request.headers.get("x-wearable-dashboard") != "1"
        ):
            return JSONResponse({"error": {"message": "Dashboard controls require a same-origin request"}}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "media-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(Rejected)
    async def rejected(_request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, exc.status)

    @app.get("/")
    def index():
        return FileResponse(ASSETS / "index.html", media_type="text/html")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(ASSETS / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/wearable-icon.png")
    def wearable_icon():
        return FileResponse(ASSETS / "wearable-icon.png", media_type="image/png")

    @app.get("/app.js")
    def javascript():
        return FileResponse(ASSETS / "app.js", media_type="text/javascript")

    @app.get("/dashboard-state.mjs")
    def dashboard_state_script():
        return FileResponse(ASSETS / "dashboard-state.mjs", media_type="text/javascript")

    @app.get("/theme.js")
    def theme_script():
        return FileResponse(ASSETS / "theme.js", media_type="text/javascript")

    @app.get("/style.css")
    def css():
        return FileResponse(ASSETS / "style.css", media_type="text/css")

    @app.get("/review.css")
    def review_css():
        return FileResponse(ASSETS / "review.css", media_type="text/css")

    @app.get("/workspace.css")
    def workspace_css():
        return FileResponse(ASSETS / "workspace.css", media_type="text/css")

    @app.get("/api/status")
    def status_strip(device: Identifier | None = None):
        return status.snapshot(device)

    @app.get("/api/day/{device}")
    def recording_day(device: Identifier, day: date):
        result = day_index.day(device, day)
        with store.connect() as connection:
            pending, retrying = pending_proposals(store.root, connection, device)
            result["battery_monitor"] = day_samples(connection, device, result["start"], result["end"])
        approvals = approvals_for_day(pending, result["blocks"])
        trusted = [block for block in result["blocks"] if not block["uncertain"]]
        ids = {block["recording"] for block in trusted}
        conversations = [group for group in day_index.conversations(device, set(), day)[0]
                         if any(rec["recording_id"] in ids for rec in group["recordings"])] if ids else []
        result.update(approvals=approvals[:3], approval_count=len(approvals),
                      adapter_offline=not (hermes_adapter and remote_origin) or retrying,
                      captured_seconds=sum(block["end"]-block["start"] for block in trusted),
                      conversation_count=len(conversations), conversations=conversations[:4])
        return result

    @app.get("/api/conversations/{device}")
    def conversations(device: Identifier, view: Literal["conversations", "raw"] = "conversations",
                      filter: Literal["all", "speech", "review"] = "speech", page: int = 1, day: date | None = None):
        if not 1 <= page <= 10000:
            raise Rejected(422, "INVALID_PAGE", "Choose a page between 1 and 10,000")
        review_ids = set()
        if filter == "review":
            with store.connect() as connection:
                items, _ = pending_proposals(store.root, connection, device)
            review_ids = {span["recording"] for item in items for span in item["sources"]}
        groups, day_ids = day_index.conversations(device, review_ids, day or date.today())
        if view == "raw":
            rows = sorted((rec for group in groups for rec in group["recordings"] if rec["recording_id"] in day_ids),
                          key=lambda rec: rec["order"])
            if filter == "speech":
                rows = [rec for rec in rows if rec["speech"] == "words" or rec["processing"]]
            elif filter == "review":
                rows = [rec for rec in rows if rec["needs_review"]]
        else:
            rows = [group for group in groups if filter == "all" or
                    (group["speech"] or group["processing"] if filter == "speech" else group["needs_review"])]
        size = 25
        return {"items": rows[(page-1)*size:page*size], "has_more": len(rows) > page*size}

    @app.get("/api/inbox/{device}")
    def review_inbox(device: Identifier, window: Identifier | None = None):
        with store.connect() as connection:
            return {**list_inbox(store.root, connection, device, window),
                    "handoff_configured": bool(hermes_adapter and remote_origin)}

    @app.put("/api/hermes/task-handoff")
    def control_task_handoff(update: Pause):
        pause_handoff(store.root, update.paused)
        return {"paused": update.paused}

    @app.post("/api/inbox/{device}/ranges", status_code=202)
    def manual_review(device: Identifier, update: ManualRange):
        return {"window": queue_range(store.root, device, update)}

    @app.put("/api/inbox/{device}/{window}/{item}")
    def save_inbox_decision(device: Identifier, window: Identifier, item: Identifier, update: Decision):
        with store.connect() as connection:
            decide(store.root, connection, device, window, item, update)
        return {"saved": True}

    @app.get("/api/overview")
    def overview(device: Identifier | None = None, page: int | None = None):
        if page is not None and not 1 <= page <= 10000:
            raise Rejected(422,"INVALID_PAGE","Choose a page between 1 and 10,000")
        requested = device
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with store.connect() as connection:
            connection.execute("BEGIN")
            devices = connection.execute(
                """SELECT device_id FROM device_status UNION SELECT device_id FROM segments
                   UNION SELECT device_id FROM device_settings ORDER BY device_id"""
            ).fetchall()
            cards = []
            for item in devices:
                device = item["device_id"]
                row = connection.execute("SELECT seen_at,payload FROM device_status WHERE device_id=?", (device,)).fetchone()
                sync = connection.execute(
                    """SELECT count(*) FILTER (WHERE ingested_at>=?) AS today, max(ingested_at) AS last_upload
                       FROM segments WHERE device_id=?""", (today, device),
                ).fetchone()
                status = json.loads(row["payload"]) if row else None
                applied = latest(connection, device, status["applied_revision"]) if status else None
                if applied and status.get("applied_config"):
                    applied.update(status["applied_config"])
                cards.append({"id": device, "status": status, "desired": latest(connection, device),
                              "applied": applied, "seen_at": row["seen_at"] if row else sync["last_upload"], **dict(sync)})
            paused = bool(connection.execute("SELECT paused FROM worker_control WHERE id=1").fetchone()[0])
            failures = connection.execute("SELECT happened,device_id,code,source FROM failures ORDER BY id DESC LIMIT 12").fetchall()
            purges = connection.execute("SELECT device_id,recording_id FROM deleted_recordings WHERE purged=0 LIMIT 50").fetchall()
            days = connection.execute("SELECT retention_days FROM dashboard_policy WHERE id=1").fetchone()[0]
        requested = requested if requested is not None else (cards[0]["id"] if cards else None)
        recordings, more = day_index.page(requested,page,50) if page is not None else ([], False)
        by_device = {card["id"]: card for card in cards}
        events = []
        for row in failures:
            card = by_device.get(row["device_id"], {})
            events.append(describe_event(dict(row), card.get("status"), card.get("seen_at"), card.get("last_upload")))
        return {"devices": cards, "worker": worker_state(store, paused), "failures": [dict(row) for row in failures],
                "events": events,
                "recordings": recordings, "purge_pending": [dict(row) for row in purges],
                "retention_days": days, "alerts": alerts(cards),
                "pending_items": pending_snapshot[1] if pending_snapshot and time.monotonic() - pending_snapshot[0] < 120 else None,
                "page":page,"has_more":more,"battery":day_index.battery(requested)}

    @app.post("/api/hermes/pending")
    def pending(update: PendingSnapshot):
        nonlocal pending_snapshot
        pending_snapshot = (time.monotonic(), [item.model_dump() for item in update.items])
        return {"stored": True}

    @app.get("/api/health-alerts")
    def health_alerts():
        with store.connect() as db:
            rows = db.execute("""SELECT device_id AS id, seen_at, payload,
                (SELECT MAX(s.ingested_at) FROM segments s WHERE s.device_id=d.device_id) AS last_upload FROM device_status d
                UNION ALL SELECT s.device_id, NULL, NULL, MAX(s.ingested_at) FROM segments s
                WHERE NOT EXISTS(SELECT 1 FROM device_status d WHERE d.device_id=s.device_id) GROUP BY s.device_id""")
            return {"alerts": alerts([{"id": r["id"], "seen_at": r["seen_at"], "last_upload": r["last_upload"],
                                      "status": json.loads(r["payload"]) if r["payload"] else None} for r in rows])}

    @app.put("/api/retention")
    def policy(update: Retention):
        with store.connect() as db:
            db.execute("UPDATE dashboard_policy SET retention_days=? WHERE id=1", (update.retention_days,))
        return {"retention_days": update.retention_days}

    @app.post("/api/privacy/{device}")
    def privacy(device: Identifier, update: RecentDelete):
        if not update.confirm or update.minutes not in (10, 60):
            raise Rejected(400, "CONFIRM_REQUIRED", "Confirm a 10- or 60-minute privacy window")
        end = time.time()
        start = end - update.minutes*60
        for _ in range(3):
            head, keys = day_index.privacy_candidates(device,start,end)
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM segments WHERE rowid>? AND device_id=? LIMIT 1",
                              (head,device)).fetchone():
                    continue
                db.execute("INSERT INTO privacy_windows VALUES (?,?,?)", (device,start,end))
                db.executemany("INSERT OR IGNORE INTO deleted_recordings(device_id,recording_id) VALUES (?,?)",
                               ((device,key) for key in keys))
                break
        else:
            raise Rejected(409,"UPLOAD_IN_PROGRESS","Recordings are still syncing. Retry the privacy delete shortly.")
        day_index.forget_deleted()
        for key in keys:
            try:
                purge_recording(store, device, key)
            except Rejected:
                continue
        return {"matched": len(keys)}

    @app.get("/api/search/{device}")
    def search(device: Identifier, q: str = "", mine: bool = False):
        terms = q.casefold().split()
        if (not terms and not mine) or len(q) > 200:
            return {"matches": []}
        matches = []
        with store.connect() as db:
            rows = db.execute("""SELECT r.*,a.payload FROM recordings r
                LEFT JOIN recording_annotations a USING(device_id,recording_id)
                WHERE r.device_id=? AND (NOT ? OR r.result_engine='faster-whisper')
                AND NOT EXISTS(SELECT 1 FROM deleted_recordings d
                WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id) ORDER BY changed_at DESC""", (device,mine))
            for row in rows:
                note = json.loads(row["payload"] or "{}")
                spans = transcript(store, row, note.get("speakers", {}), note.get("anthony_passages", ()), note.get("not_anthony_passages", ()))
                matches.extend({**span, "recording_id": row["recording_id"]} for span in spans
                               if (not mine or span.get("is_anthony")) and
                               all(term in span["text"].casefold() for term in terms))
                if len(matches) >= 100:
                    break
        return {"matches": matches[:100]}

    @app.get("/api/moments/{device}")
    def moments(device: Identifier, state: Literal["pending", "kept", "dismissed"] = "pending", page: int = 1):
        if not 1 <= page <= 10000:
            raise Rejected(422, "INVALID_PAGE", "Choose a page between 1 and 10,000")
        items = []
        with store.connect() as db:
            recordings = db.execute(
                """SELECT * FROM recordings r WHERE device_id=? AND revision=done_revision AND result_engine='faster-whisper' AND result_path IS NOT NULL
                   AND NOT EXISTS(SELECT 1 FROM deleted_recordings d
                       WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id)
                   ORDER BY changed_at DESC, recording_id LIMIT 51 OFFSET ?""", (device, (page - 1) * 50)
            ).fetchall()
            for row in recordings[:50]:
                reviews = dict(db.execute(
                    "SELECT moment_id,state FROM moment_reviews WHERE device_id=? AND recording_id=?",
                    (device, row["recording_id"]),
                ))
                items.extend({**moment, "recording_id": row["recording_id"]}
                             for moment in recording_moments(store, row)
                             if reviews.get(moment["id"], "pending") == state)
        return {"items": items, "has_more": len(recordings) > 50}

    @app.put("/api/recordings/{device}/{recording}/moments/{moment_id}")
    def review_moment(device: Identifier, recording: Identifier, moment_id: Identifier, update: MomentReview):
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = active_recording(db, device, recording)
            if not row or not any(m["id"] == moment_id for m in recording_moments(store, row)):
                raise Rejected(404, "MOMENT_NOT_FOUND", "This moment is unavailable. Refresh the inbox.")
            db.execute("""INSERT INTO moment_reviews VALUES (?,?,?,?)
                          ON CONFLICT(device_id,recording_id,moment_id) DO UPDATE SET state=excluded.state""",
                       (device, recording, moment_id, update.state))
        return {"state": update.state}

    @app.get("/api/recordings/{device}/{recording}/transcript")
    def read_transcript(device: Identifier, recording: Identifier, citation: Identifier | None = None):
        with store.connect() as db:
            row = active_recording(db,device,recording)
            if not row:
                raise Rejected(404,"RECORDING_NOT_FOUND","Recording not found")
            note = db.execute("SELECT payload FROM recording_annotations WHERE device_id=? AND recording_id=?",
                              (device,recording)).fetchone()
            pruned = db.execute("SELECT 1 FROM pruned_audio WHERE device_id=? AND recording_id=?",(device,recording)).fetchone()
            if citation is not None and (pruned or row["result_engine"] != "faster-whisper" or
                                         row["done_revision"] != row["revision"] or
                                         digest([row["revision"], row["result_path"]]) != citation):
                raise Rejected(410, "SOURCE_AUDIO_UNAVAILABLE", "Source audio unavailable")
            warnings = capture_warnings(store, db, device, recording)
        annotation = json.loads(note["payload"]) if note else {"tag":"","speakers":{}}
        day_index.ensure()
        with day_index.connect() as db:
            session = db.execute("SELECT seconds FROM session WHERE device=? AND recording=?",(device,recording)).fetchone()
            parts = db.execute("SELECT seq,marks,offset FROM span WHERE device=? AND recording=? ORDER BY seq",
                               (device, recording)).fetchall()
            bookmarks = [part["offset"]+mark/RATE for part in parts for mark in json.loads(part["marks"])]
        artifact_path = store.root / row["result_path"] if row["result_path"] else None
        artifact = sidecar(artifact_path) if artifact_path else {}
        provisional = row["result_engine"] == "speech-preview" or bool(artifact.get("provisional"))
        stale_feedback = False
        if not provisional and artifact.get("speaker_feedback_hash"):
            sampled_at = artifact.get("speaker_feedback_sampled_at")
            if sampled_at is None:
                try:
                    sampled_at = artifact_path.stat().st_mtime
                except OSError:
                    sampled_at = time.time()
            with store.connect() as db:
                newer = db.execute("""SELECT 1 FROM recording_annotations
                    WHERE device_id=? AND recording_id<>?
                    AND json_extract(payload,'$.speaker_feedback_changed_at')>? LIMIT 1""",
                    (device, recording, sampled_at)).fetchone()
                stale_feedback = bool(newer) and artifact["speaker_feedback_hash"] != speaker_feedback_hash(
                    confirmed_speaker_rows(db, device, recording))
        return {"annotation":annotation,"spans":transcript(store,row,annotation["speakers"],annotation.get("anthony_passages", ()), annotation.get("not_anthony_passages", ())),
                "provisional": provisional,
                "speaker_feedback_stale": stale_feedback,
                "capture_warnings": warnings,
                "gaps":artifact.get("gaps", []),
                "speech_gaps":artifact.get("speech_gaps", []),
                "recording":{"seconds":session[0] if session else 0,"bookmarks":bookmarks,
                             "chunks":[{"sequence":part["seq"],"offset":part["offset"]} for part in parts],
                             "playable":bool(row["result_path"] and row["done_revision"]==row["revision"] and not pruned)}}

    @app.put("/api/recordings/{device}/{recording}/speaker-feedback")
    def speaker_feedback(device: Identifier, recording: Identifier, update: PassageFeedback):
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = active_recording(db, device, recording)
            if not row:
                raise Rejected(404, "RECORDING_NOT_FOUND", "Recording not found")
            requested = update.model_dump(exclude={"confirmed", "negative"})
            if (row["result_engine"] != "faster-whisper" or row["revision"] != row["done_revision"] or
                    not row["result_path"] or sidecar(store.root / row["result_path"]).get("provisional")):
                raise Rejected(409, "PASSAGE_CHANGED", "Refresh the transcript before confirming the speaker")
            note = db.execute("SELECT payload FROM recording_annotations WHERE device_id=? AND recording_id=?",
                              (device, recording)).fetchone()
            payload = json.loads(note["payload"]) if note else {"tag": "", "speakers": {}}
            spans = transcript(store, row, {}, payload.get("anthony_passages", ()),
                               payload.get("not_anthony_passages", ()))
            matches = [span for span in spans
                       if all(span[field] == requested[field] for field in ("start_s", "end_s", "text"))]
            if len(matches) != 1:
                raise Rejected(409, "PASSAGE_CHANGED", "Refresh the transcript before confirming the speaker")
            before = speaker_passages(payload)
            span = matches[0]
            field = "not_anthony_passages" if update.negative else "anthony_passages"
            other = "anthony_passages" if update.negative else "not_anthony_passages"
            passages = [entry for entry in payload.get(field, ()) if not passage_matches(span, entry)]
            if update.confirmed:
                if len(passages) >= 100:
                    raise Rejected(422, "FEEDBACK_LIMIT", "This recording has 100 confirmed passages")
                passages.append({field: span[field] for field in ("start_s", "end_s", "text")})
                payload[other] = [entry for entry in payload.get(other, ()) if not passage_matches(span, entry)]
            payload[field] = passages
            if speaker_passages(payload) != before:
                payload["speaker_feedback_changed_at"] = time.time()
            db.execute("""INSERT INTO recording_annotations VALUES (?,?,?) ON CONFLICT(device_id,recording_id)
                          DO UPDATE SET payload=excluded.payload""", (device, recording, json.dumps(payload)))
        return {"saved": True}

    @app.put("/api/recordings/{device}/{recording}/annotation")
    def annotate(device: Identifier, recording: Identifier, update: ReviewUpdate):
        if any(not key or len(key)>60 or not name.strip() or len(name)>80 for key,name in update.speakers.items()):
            raise Rejected(422,"INVALID_SPEAKER","Speaker labels must contain 1â€“80 characters")
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = active_recording(db,device,recording)
            if not row:
                raise Rejected(404,"RECORDING_NOT_FOUND","Recording not found")
            note = db.execute("SELECT payload FROM recording_annotations WHERE device_id=? AND recording_id=?",
                              (device, recording)).fetchone()
            payload = update.model_dump(exclude_none=True)
            previous = json.loads(note["payload"]) if note else {}
            if "not_anthony_passages" in previous:
                payload["not_anthony_passages"] = previous["not_anthony_passages"]
            if update.anthony_passages is not None:
                if row["result_engine"] != "faster-whisper":
                    raise Rejected(409, "PASSAGE_CHANGED", "Full transcript pending")
                payload["not_anthony_passages"] = [entry for entry in payload.get("not_anthony_passages", ())
                    if not any(passage_matches(entry, confirmed) for confirmed in payload["anthony_passages"])]
                spans = transcript(store, row, {}, previous.get("anthony_passages", ()),
                                   previous.get("not_anthony_passages", ()))
                if any(p["end_s"] <= p["start_s"] or sum(passage_matches(s, p) for s in spans) != 1
                       for p in payload["anthony_passages"]):
                    raise Rejected(409, "PASSAGE_CHANGED", "A corrected passage no longer matches the transcript")
            elif "anthony_passages" in previous:
                payload["anthony_passages"] = previous["anthony_passages"]
            if speaker_passages(payload) != speaker_passages(previous):
                payload["speaker_feedback_changed_at"] = time.time()
            elif "speaker_feedback_changed_at" in previous:
                payload["speaker_feedback_changed_at"] = previous["speaker_feedback_changed_at"]
            db.execute("""INSERT INTO recording_annotations VALUES (?,?,?) ON CONFLICT(device_id,recording_id)
                          DO UPDATE SET payload=excluded.payload""",(device,recording,json.dumps(payload)))
        return {"saved": True}

    @app.put("/api/devices/{device}/settings")
    def settings(device: Identifier, update: SaveSettings):
        if update.tx_quarter_dbm not in TX_VALUES:
            raise Rejected(422, "INVALID_TX_POWER", "Select a supported Wi-Fi TX power")
        with store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = latest(connection, device)
            if update.expected_revision != previous["revision"]:
                raise Rejected(409, "SETTINGS_CHANGED", "Settings changed elsewhere. Refresh and try again.")
            changes = update.model_dump(exclude={"expected_revision"})
            if all(previous[key] == value for key, value in changes.items()):
                return previous
            revision = previous["revision"] + 1
            connection.execute("INSERT INTO device_settings VALUES (?,?,?)",
                               (device, revision, json.dumps(changes)))
            return {"revision": revision, **changes}

    @app.post("/api/worker")
    def pause(update: Pause):
        with store.connect() as connection:
            connection.execute("UPDATE worker_control SET paused=? WHERE id=1", (update.paused,))
        return worker_state(store, update.paused)

    @app.post("/api/recordings/{device}/{recording}/rerun")
    def rerun(device: Identifier, recording: Identifier):
        with store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if active_recording(connection, device, recording) is None:
                raise Rejected(404, "RECORDING_NOT_FOUND", "Recording not found")
            if connection.execute("SELECT 1 FROM pruned_audio WHERE device_id=? AND recording_id=?",(device,recording)).fetchone():
                raise Rejected(410, "AUDIO_PRUNED", "Audio expired under the local retention policy")
            for table in ("segment_speech","segment_speech_preview"):
                connection.execute(f"""DELETE FROM {table} WHERE receipt_id IN
                    (SELECT receipt_id FROM segments WHERE device_id=? AND recording_id=?)""", (device, recording))
            connection.execute(
                """UPDATE recordings SET work_epoch=work_epoch+1,done_revision=0,retry_after=0,last_error=NULL
                   WHERE device_id=? AND recording_id=?""", (device, recording)
            )
        return {"queued": True}

    @app.delete("/api/recordings/{device}/{recording}")
    def delete(device: Identifier, recording: Identifier, body: ConfirmDelete):
        if body.confirm != recording:
            raise Rejected(400, "CONFIRM_REQUIRED", "Confirm the recording name before deleting")
        try:
            purge_recording(store, device, recording)
        finally:
            day_index.forget_deleted()
        return {"deleted": True}

    @app.get("/api/recordings/{device}/{recording}/audio")
    @app.head("/api/recordings/{device}/{recording}/audio")
    def audio(device: Identifier, recording: Identifier, citation: Identifier | None = None):
        with store.connect() as connection:
            row = active_recording(connection, device, recording)
            if citation is not None and (not row or row["result_engine"] != "faster-whisper" or
                                         row["done_revision"] != row["revision"] or
                                         digest([row["revision"], row["result_path"]]) != citation):
                raise Rejected(410, "SOURCE_AUDIO_UNAVAILABLE", "Source audio unavailable")
            if connection.execute("SELECT 1 FROM pruned_audio WHERE device_id=? AND recording_id=?",(device,recording)).fetchone():
                if citation is not None:
                    raise Rejected(410, "SOURCE_AUDIO_UNAVAILABLE", "Source audio unavailable")
                raise Rejected(410, "AUDIO_PRUNED", "Audio expired under the local retention policy")
        if row and row["done_revision"] == row["revision"] and row["result_path"]:
            directory = store.root / "processed" / stable_id(device, recording)
            artifact = store.root / row["result_path"]
            name = read_json(artifact).get("wav_file")
            if isinstance(name, str) and Path(name).name == name and name.endswith(".wav"):
                path = (directory / name).resolve()
                if path.parent == directory.resolve() and path.is_file():
                    return FileResponse(path, media_type="audio/wav")
        raise Rejected(404, "AUDIO_NOT_READY", "A stitched WAV is not available")

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--intake-url", default="http://127.0.0.1:8765/healthz")
    parser.add_argument("--intake-ca", type=Path)
    parser.add_argument("--remote-origin", help="Exact HTTPS origin of the private dashboard proxy")
    parser.add_argument("--hermes-task-adapter", help="Loopback URL for an atomic Hermes task adapter")
    parser.add_argument("--hermes-task-token-file", type=Path, help="Private adapter authentication token")
    args = parser.parse_args()
    if args.hermes_task_adapter and (not args.hermes_task_token_file or not args.remote_origin):
        parser.error("Hermes handoff requires a token file and the private dashboard origin")
    adapter = (LocalAdapter(args.hermes_task_adapter, args.hermes_task_token_file.read_text().strip())
               if args.hermes_task_adapter else None)
    uvicorn.run(create_app(args.data_dir, args.port, args.intake_url, args.intake_ca, args.remote_origin, adapter), host="127.0.0.1", port=args.port,
                proxy_headers=False, access_log=False)
