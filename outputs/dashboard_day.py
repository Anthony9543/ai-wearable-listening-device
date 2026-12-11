"""Read-only projections for conversations, decision cards, and device events."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import sqlite3

from review_inbox import current_recordings, visible_proposal


CONVERSATION_GAP_SECONDS = 120

EVENTS = {
    "UPLOAD_TRANSPORT": "The upload connection was interrupted.",
    "UPLOAD_READ_TIMEOUT": "The upload took too long to arrive.",
    "CLIENT_DISCONNECT": "The wearable disconnected during an upload.",
    "UPLOAD_RECEIPT_MISSING": "The wearable could not confirm the upload.",
    "DOCK_RELEASED": "The wearable was undocked during sync.",
    "SD_UNAVAILABLE": "The wearable could not access its SD card.",
    "SD_CAPTURE_FAILED": "The wearable could not save audio to its SD card.",
    "SD_SPACE_LOW": "The SD card is running low on space.",
    "LOW_BATTERY": "Recording paused because the battery is low.",
    "STORAGE_UNAVAILABLE": "The PC could not save the recording.",
    "PC_PROTOCOL_OLD": "The PC software needs an update before sync can continue.",
    "SETTINGS_REVISION_REGRESSED": "The wearable reported an older settings revision.",
    "UNKNOWN_SETTINGS_REVISION": "The PC did not recognize the recording settings revision.",
    "SEGMENT_SETTINGS_MISMATCH": "The recording did not match its saved settings.",
    "DEVICE_MISMATCH": "The upload did not match the enrolled wearable.",
    "INVALID_SIGNATURE": "The upload could not be authenticated.",
    "CHECKSUM_MISMATCH": "The recording did not arrive intact.",
    "SEGMENT_CONFLICT": "An upload differed from a clip already saved.",
    "FINAL_SEGMENT_CONFLICT": "The recording’s last clip did not match its earlier report.",
    "RECORDING_SEAL_CONFLICT": "The recording’s seal did not match its earlier report.",
    "INVALID_ADPCM": "The upload contained unreadable audio.",
    "INVALID_MULTIPART": "The upload arrived in an unreadable format.",
    "EXPECTED_MULTIPART": "The upload format was not recognized.",
    "PCM_LENGTH_MISMATCH": "The audio length did not match its report.",
    "INVALID_LENGTH": "The audio length was outside the supported range.",
    "INVALID_METADATA": "The upload details could not be read.",
    "INVALID_BOOKMARK": "A bookmark fell outside the recording.",
    "UNSUPPORTED_FORMAT": "The audio format is not supported.",
    "UPLOAD_TOO_LARGE": "The upload exceeded the size limit.",
    "SECURE_MIC_REQUIRED": "The wearable needs the secure microphone configuration.",
    "UPLOAD_REJECTED": "The PC could not accept this upload.",
}
SD_EVENTS = {"SD_UNAVAILABLE", "SD_CAPTURE_FAILED", "SD_SPACE_LOW"}
UPLOAD_EVENTS = set(EVENTS) - SD_EVENTS - {
    "LOW_BATTERY", "STORAGE_UNAVAILABLE", "PC_PROTOCOL_OLD", "SETTINGS_REVISION_REGRESSED",
    "UNKNOWN_SETTINGS_REVISION", "INVALID_SIGNATURE", "DEVICE_MISMATCH",
}
AUTH_EVENTS = {"INVALID_SIGNATURE", "DEVICE_MISMATCH"}
AUTH_RECOVERY = {
    **dict.fromkeys(AUTH_EVENTS, "Check that the wearable ID and its private configuration match the PC enrollment. Dock it again after checking, then refresh Diagnostics."),
    "SECURE_CONTROL_REQUIRED": "Check that the board uses the provisioned HTTPS address and signed device controls, then dock it again.",
    "SECURE_MIC_REQUIRED": "Check that the board uses the provisioned HTTPS address and signed microphone uploads, then dock it again.",
    "STALE_CONTROL": "Dock the wearable so it can synchronize its clock, then refresh Diagnostics.",
}


def describe_event(event, status, seen_at, last_upload):
    code = event["code"]
    if code in SD_EVENTS:
        recovered = bool(
            status and seen_at and seen_at > event["happened"]
            and status.get("sd_free_bytes") is not None and status.get("last_error") not in SD_EVENTS
            and (code != "SD_SPACE_LOW" or status.get("storage_full") is False)
        )
    elif event.get("device_id") and event.get("source") == "intake-status":
        recovered = bool(code in AUTH_EVENTS and seen_at and seen_at > event["happened"])
    else:
        origin = event.get("source")
        upload_event = (code in UPLOAD_EVENTS and origin not in {"intake-status", "intake-control"}
                        or code in AUTH_EVENTS and origin in {"intake-upload", "device"})
        recovered = bool(upload_event and last_upload and last_upload > event["happened"]
                         and event.get("device_id"))
    return {**event, "description": EVENTS.get(code, code), "recovered": recovered,
            "active": bool(status and status.get("last_error") == code and not recovered),
            "auth_recovery": AUTH_RECOVERY.get(code)}


def first_phrase(spans):
    for span in spans:
        text = " ".join(span["text"].split()).strip(" .?!")
        if sum(char.isalnum() for char in text) >= 5:
            return text if len(text) <= 64 else text[:61].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return None


def group_conversations(recordings):
    """Group trusted times per device. Unknown times stay as separate conversations."""
    devices = defaultdict(list)
    for recording in recordings:
        devices[recording["device_id"]].append(recording)
    groups = []
    for device, entries in devices.items():
        entries.sort(key=lambda r: (r["timestamp"] is None, r["timestamp"] or 0, r["recording_id"]))
        active = None
        for rec in entries:
            start = rec["timestamp"]
            trusted = start is not None and not rec["time_uncertain"]
            end = (rec.get("end") or start + rec["seconds"]) if trusted else None
            if not (trusted and active and active["end"] is not None
                    and start - active["end"] <= CONVERSATION_GAP_SECONDS):
                active = {"id": rec["recording_id"], "device_id": device, "start": start,
                          "end": end, "seconds": 0, "speakers": [], "title": None, "speech": False,
                          "recordings": [], "needs_review": False, "processing": False}
                groups.append(active)
            if trusted:
                active["end"] = max(active["end"], end)
            active["recordings"].append(rec)
            active["seconds"] += rec["seconds"]
            for speaker in rec["speakers"]:
                if speaker not in active["speakers"]:
                    active["speakers"].append(speaker)
            active["title"] = active["title"] or rec.get("title")
            active["speech"] |= rec["speech"] == "words"
            active["processing"] |= rec.get("processing", False)
            active["needs_review"] |= rec.get("needs_review", False)
    for group in groups:
        if not group["title"]:
            start = group["start"]
            clock = datetime.fromtimestamp(start).strftime("%I:%M %p").lstrip("0") if start is not None else None
            group["title"] = f"Conversation at {clock}" if clock else "Conversation · Time unknown"
        if not group["speakers"]:
            group["speakers"] = ["Unknown"]
    if len(devices) == 1 and all("order" in rec for rec in recordings):
        return sorted(groups, key=lambda group: min(rec["order"] for rec in group["recordings"]))
    return sorted(groups, key=lambda g: (g["start"] is not None, g["start"] or 0, g["device_id"], g["id"]), reverse=True)


def pending_proposals(root, source, device):
    path = root / "after-dock.sqlite3"
    if not path.is_file():
        return [], False
    current = current_recordings(source, device)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"inbox_items", "review_windows"} <= tables:
            return [], False
        rows = db.execute("""SELECT i.id,i.version,i.proposal,i.window_id FROM inbox_items i
            JOIN review_windows w ON w.id=i.window_id WHERE w.device=? AND i.state='pending'
            AND i.proposal IS NOT NULL ORDER BY w.end DESC,i.id""", (device,))
        items = []
        for row in rows:
            proposal = visible_proposal(row["proposal"], current)
            if proposal:
                items.append({"id": row["id"], "version": row["version"], "window": row["window_id"],
                              "kind": proposal["kind"], "title": proposal["title"], "sources": proposal["sources"]})
        retrying = "hermes_handoff_retry" in tables and bool(db.execute("""SELECT 1 FROM hermes_handoff_retry h
            JOIN inbox_items i ON i.id=h.item_id JOIN review_windows w ON w.id=i.window_id
            WHERE w.device=? LIMIT 1""", (device,)).fetchone())
    return items, retrying


def approvals_for_day(items, blocks):
    by_recording = defaultdict(list)
    for block in blocks:
        if not block["uncertain"]:
            by_recording[block["recording"]].append(block)
    result = []
    for item in items:
        times = []
        for span in item["sources"]:
            for block in by_recording.get(span["recording"], ()):
                offset = span["start_s"] - block["offset"]
                if 0 <= offset < block["end"] - block["start"]:
                    times.append(block["start"] + offset)
        if times:
            result.append({**{key: value for key, value in item.items() if key != "sources"}, "source_time": min(times)})
    return sorted(result, key=lambda item: (-item["source_time"], item["id"]))
