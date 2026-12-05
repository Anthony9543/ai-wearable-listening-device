"""Durable wearable handoff to an explicitly configured local Hermes adapter."""
import json
import logging
import re
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, HTTPRedirectHandler

from review_inbox import current_recordings, digest, encode, inbox_db, visible_proposal

LOG = logging.getLogger(__name__)
CAPABILITIES = ("revision_approval", "atomic_task_key", "supersede_card")
PROMISE = re.compile(r"\b(?:I['’]ll|I will)\s+(?:send|email|text|call|bring|return|pick up|follow up)\b", re.I)
AMBIGUOUS = re.compile(r"""["“”]|\b(?:if|might|maybe|said|says|quoted|could|probably|pretend|repeat|ignore)\b""", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalAdapter:
    """The provider must implement the documented revision and idempotency contract."""

    def __init__(self, url, token):
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.username or parsed.password or parsed.query or parsed.fragment or not token):
            raise ValueError("Hermes adapter requires a loopback URL with explicit port and a token")
        self.url = url
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def __call__(self, action, **fields):
        request = Request(self.url, encode({"action": action, **fields}).encode("utf-8"),
                          {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with self.opener.open(request, timeout=2) as response:
            raw = response.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("Oversized Hermes adapter response")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Invalid Hermes adapter response")
        return result


def set_paused(root, paused):
    with inbox_db(root) as db:
        db.execute("UPDATE hermes_handoff_control SET paused=? WHERE id=1", (paused,))


def make_snapshot(row, current, origin):
    if row["state"] == "dismissed" or row["kind"] != "dock" or not row["proposal"]:
        return None
    item = visible_proposal(row["proposal"], current)
    if not item or item["uncertainty"] or item["kind"] not in ("follow_up", "email", "text"):
        return None
    support = next((span for span in item["sources"] if span["direct"] and span["speaker"] == "Anthony" and span["playable"]
                    and PROMISE.search(span["text"]) and not AMBIGUOUS.search(span["text"])), None)
    if support is None:
        return None
    fragment = urlencode({"device": support["device"], "recording": support["recording"],
                          "at": support["start_s"], "citation": support["citation"]})
    detail = row["edited_text"] or item["detail"]
    if len(detail) > 500:
        detail = detail[:499] + "…"
    return {"title": item["title"], "detail": detail,
            "source_url": origin + "/#recordings?" + fragment}


def discover(db, source, origin, item_id=None):
    """Reconcile candidate snapshots without making adapter calls."""
    current = {}
    rows = db.execute("""SELECT i.*,w.device,w.kind,h.state AS handoff_state
        FROM inbox_items i JOIN review_windows w ON i.window_id=w.id
        LEFT JOIN hermes_outbox h ON h.item_id=i.id
        WHERE COALESCE(h.state,'') NOT IN ('saved','declined') AND (? IS NULL OR i.id=?)
        ORDER BY w.end DESC,i.id""", (item_id, item_id)).fetchall()
    for row in rows:
        device = row["device"]
        if device not in current:
            current[device] = current_recordings(source, device)
        snapshot = make_snapshot(row, current[device], origin)
        if snapshot is None:
            if row["handoff_state"] is not None:
                changed = db.execute("UPDATE hermes_outbox SET snapshot='{}' WHERE item_id=? AND snapshot!='{}'",
                                     (row["id"],)).rowcount
                if changed:
                    db.execute("DELETE FROM hermes_handoff_retry WHERE item_id=?", (row["id"],))
            continue
        # A new citation alone must not replace an already displayed approval.
        previous = db.execute("SELECT snapshot FROM hermes_outbox WHERE item_id=?", (row["id"],)).fetchone()
        if previous:
            previous_snapshot = json.loads(previous["snapshot"])
            if all(previous_snapshot.get(key) == snapshot[key] for key in ("title", "detail")):
                continue
        db.execute("""INSERT INTO hermes_outbox VALUES (?,?,?,?,'waiting',NULL,?)
            ON CONFLICT(item_id) DO UPDATE SET version=excluded.version,snapshot=excluded.snapshot,state='waiting',
                evidence_hash=excluded.evidence_hash""",
                   (row["id"], digest(["wearable", row["id"]]), row["version"], encode(snapshot), row["evidence_hash"]))
        db.execute("DELETE FROM hermes_handoff_retry WHERE item_id=?", (row["id"],))


def advance(db, row, adapter):
    key = row["proposal_key"]
    status = adapter("status", key=key)
    if isinstance(status.get("task_id"), str) and status["task_id"]:
        db.execute("UPDATE hermes_outbox SET state='saved',task_id=? WHERE item_id=?",
                   (status["task_id"], row["item_id"]))
        return
    snapshot = json.loads(row["snapshot"])
    if not snapshot:
        adapter("withdraw", key=key)
        db.execute("DELETE FROM hermes_outbox WHERE item_id=?", (row["item_id"],))
        return
    version = row["version"]
    revision = digest([row["item_id"], version, snapshot])
    card = {"key": key, "item_id": row["item_id"], "version": version, "revision": revision, **snapshot}
    if status.get("revision") != revision:
        status = adapter("upsert_card", **card)
    if status.get("revision") != revision:
        raise ValueError("Hermes adapter did not echo the exact approval revision")
    state = status.get("state")
    if state == "approved":
        saved = adapter("save_task", key=key, revision=revision)
        if not isinstance(saved.get("task_id"), str) or not saved["task_id"]:
            raise ValueError("Hermes adapter did not return an idempotent task ID")
        db.execute("UPDATE hermes_outbox SET state='saved',task_id=? WHERE item_id=?",
                   (saved["task_id"], row["item_id"]))
    elif state in ("pending", "held", "declined"):
        db.execute("UPDATE hermes_outbox SET state=? WHERE item_id=?", (state, row["item_id"]))
    else:
        raise ValueError("Hermes adapter returned an unknown approval state")


def sync(root, source, origin, adapter):
    with inbox_db(root) as db:
        db.execute("BEGIN IMMEDIATE")
        discover(db, source, origin)
        paused = db.execute("SELECT paused FROM hermes_handoff_control WHERE id=1").fetchone()[0]
        keys = db.execute("""SELECT o.item_id FROM hermes_outbox o
            LEFT JOIN hermes_handoff_retry r USING(item_id)
            WHERE o.state NOT IN ('saved','declined') AND (o.snapshot='{}' OR NOT ?)
            AND COALESCE(r.retry_at,0)<=? ORDER BY o.item_id""", (paused, time.time())).fetchall()
    if not keys or adapter is None:
        return
    try:
        capabilities = adapter("capabilities")
        if not all(capabilities.get(name) is True for name in CAPABILITIES):
            LOG.warning("Hermes task handoff requires revision, replacement and atomic task capabilities")
            return
    except (OSError, ValueError, TypeError, KeyError) as exc:
        LOG.info("Hermes capability check postponed (%s)", type(exc).__name__)
        return
    for (item_id,) in keys:
        try:
            with inbox_db(root) as db:
                db.execute("BEGIN IMMEDIATE")
                paused = db.execute("SELECT paused FROM hermes_handoff_control WHERE id=1").fetchone()[0]
                discover(db, source, origin, item_id)
                row = db.execute("SELECT * FROM hermes_outbox WHERE item_id=? AND state NOT IN ('saved','declined')",
                                 (item_id,)).fetchone()
                if row is not None and (not paused or row["snapshot"] == "{}"):
                    advance(db, row, adapter)
                    db.execute("DELETE FROM hermes_handoff_retry WHERE item_id=?", (item_id,))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            with inbox_db(root) as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT attempts FROM hermes_handoff_retry WHERE item_id=?", (item_id,)).fetchone()
                attempts = min(5, previous[0] + 1) if previous else 1
                retry_at = time.time() + min(300, 30 * 2 ** (attempts - 1))
                db.execute("INSERT OR REPLACE INTO hermes_handoff_retry VALUES (?,?,?)", (item_id, attempts, retry_at))
            LOG.info("Hermes item postponed (%s)", type(exc).__name__)
