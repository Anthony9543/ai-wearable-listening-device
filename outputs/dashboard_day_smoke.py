"""Synthetic conversation and local-workspace acceptance checks."""
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
import wave

from fastapi.testclient import TestClient

from dashboard import create_app
from dashboard_day import describe_event, first_phrase, group_conversations
from fake_device import changed, segment
from protocol import RATE, parse_metadata
from review_inbox import inbox_db
from storage import Store, stable_id


DEVICE = "a-fixture-wearable"
ORIGIN = "http://127.0.0.1:8766"
HEADERS = {"Origin": ORIGIN, "X-Wearable-Dashboard": "1"}


def seed_recording(store, identifier, start, seconds=5, *, words=None, speaker=None, device=DEVICE, moment=False):
    pcm, raw = segment(identifier, device=device, complete=False, speech=bytes(RATE * 2 * seconds))
    raw = changed(raw, start_time=datetime.fromtimestamp(start, timezone.utc).isoformat())
    meta = parse_metadata(raw)
    store.put(meta, raw, pcm)
    folder = store.root / "processed" / stable_id(device, identifier)
    folder.mkdir(exist_ok=True, parents=True)
    artifact = (folder / "transcript.json").relative_to(store.root).as_posix()
    with wave.open(str(folder / "audio.wav"), "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)
    spans = [{"start_s": 0.5, "end_s": seconds - 0.5, "text": words, "speaker": speaker}] if words else []
    items = [{"id": identifier+"-moment", "start_s": 0.5, "text": words, "speaker": speaker, "rules": ["plan"]}] if moment else []
    (store.root / artifact).write_text(json.dumps({"utterances": spans, "moments": items, "wav_file": "audio.wav",
                                                  "no_speech": not spans}), encoding="utf-8")
    with store.connect() as db:
        db.execute("""UPDATE recordings SET result_engine='faster-whisper',done_revision=revision,result_path=?
                      WHERE recording_id=? AND device_id=?""", (artifact, identifier, device))
        revision = db.execute("SELECT revision FROM recordings WHERE recording_id=? AND device_id=?",
                              (identifier,device)).fetchone()[0]
    return {"recording": identifier, "revision": revision, "artifact": artifact, "start_s": 1}


def add_approvals(root, sources, when):
    with inbox_db(root) as db:
        db.execute("INSERT OR IGNORE INTO review_windows(id,device,kind,start,end) VALUES (?,?,?,?,?)",
                   ("fixture-window", DEVICE, "dock", when-60, when+3600))
        fixtures = (("send", "email", "Send the draft checklist"), ("confirm", "follow_up", "Confirm the revised appointment"))
        for (identifier, kind, title), source in zip(fixtures, sources):
            proposal = json.dumps({"kind": kind, "title": title, "sources": [source]})
            db.execute("""INSERT OR REPLACE INTO inbox_items
                (window_id,id,proposal,evidence_hash,changed_at) VALUES (?,?,?,?,?)""",
                ("fixture-window", identifier, proposal, identifier+"-evidence", when))


def populate_workspace(root):
    today = date.today()
    clock = lambda hour, minute=0: datetime.combine(today, time(hour, minute)).timestamp()
    store = Store(root)
    first = seed_recording(store,"plan",clock(9,10),25,words="Plan the materials for the studio clean-up",speaker="Anthony",moment=True)
    seed_recording(store,"plan-followup",clock(9,11),15,words="Bring the checklist and share the keys",speaker="Other 1")
    second = seed_recording(store,"appointment",clock(13,20),20,words="Confirm the appointment and review the checklist",speaker="Anthony",moment=True)
    seed_recording(store,"evening",clock(17,5),19,words="The garden plan is ready for the weekend",speaker="Other 1")
    add_approvals(root, [first,second], clock(13, 21))
    now = datetime.now().timestamp()
    status = {"firmware_version":"1.4.1","docked":True,"charging":True,"charge_state":"charging",
              "rssi_dbm":-63,"effective_tx_quarter_dbm":68,"reset_count":3,"reset_reason":"POWER_ON",
              "sd_free_bytes":15600000000,"sd_total_bytes":32000000000,"queue_count":0,"rejected_count":0,"applied_revision":0,
              "recording_enabled":True,"recording_active":False}
    with store.connect() as db:
        db.execute("INSERT OR REPLACE INTO device_status(device_id,sent_ms,seen_at,payload) VALUES(?,?,?,?)",
                   (DEVICE,int(now*1000),now,json.dumps(status)))
        if not db.execute("SELECT 1 FROM failures WHERE device_id=?", (DEVICE,)).fetchone():
            db.execute("INSERT INTO failures(happened,device_id,code,source) VALUES (?,?,?,?)",
                       (now-180,DEVICE,"UPLOAD_TRANSPORT","device"))
    return DEVICE


class WorkspaceTests(unittest.TestCase):
    def test_conversations_group_at_119_split_at_121_and_isolate_devices(self):
        def recording(id, start, device=DEVICE, title=None):
            return {"recording_id":id,"device_id":device,"timestamp":start,"time_uncertain":start is None,
                    "seconds":5,"speakers":[],"speech":None,"title":title}

        start = datetime(2026,12,7,15,42).timestamp()
        groups = group_conversations([
            recording("first",start), recording("joins",start+5+119,title="Plan the studio layout"),
            recording("splits",start+5+119+5+121), recording("different",start,"other"),
            recording("untimed",None),
        ])
        groups = {group["id"]:group for group in groups}
        self.assertEqual([r["recording_id"] for r in groups["first"]["recordings"]],["first","joins"])
        self.assertEqual(groups["first"]["title"],"Plan the studio layout")
        self.assertEqual(groups["first"]["seconds"],10)
        self.assertEqual(groups["different"]["title"],"Conversation at 3:42 PM")
        self.assertEqual(groups["untimed"]["speakers"],["Unknown"])
        self.assertEqual(groups["untimed"]["title"],"Conversation · Time unknown")
        self.assertEqual(len(groups["splits"]["recordings"]),1)
        self.assertIsNone(first_phrase([{"text":" ... "}]))

    def test_event_known_unknown_and_recovered(self):
        event = {"happened":10,"device_id":DEVICE,"code":"UPLOAD_TRANSPORT"}
        self.assertNotEqual(describe_event(event,None,None,None)["description"],event["code"])
        self.assertTrue(describe_event(event,None,None,11)["recovered"])
        self.assertFalse(describe_event(event,None,None,9)["recovered"])
        sd = {**event,"code":"SD_UNAVAILABLE"}
        self.assertFalse(describe_event(sd,{"last_error":"SD_UNAVAILABLE","sd_free_bytes":0},11,None)["recovered"])
        self.assertTrue(describe_event(sd,{"sd_free_bytes":800},11,None)["recovered"])
        unknown = describe_event({**event,"code":"UNRECOGNIZED_CODE"},None,None,None)
        self.assertEqual(unknown["description"],"UNRECOGNIZED_CODE")
        ambiguous={**event,"code":"INVALID_SIGNATURE","source":"intake"}
        self.assertFalse(describe_event(ambiguous,None,11,11)["recovered"])
        self.assertFalse(describe_event({**ambiguous,"source":"intake-status"},None,9,11)["recovered"])
        self.assertTrue(describe_event({**ambiguous,"source":"intake-status"},None,11,None)["recovered"])
        self.assertTrue(describe_event({**ambiguous,"source":"intake-upload"},None,9,11)["recovered"])
        settings={**event,"code":"SETTINGS_REVISION_REGRESSED","source":"device"}
        self.assertFalse(describe_event(settings,None,11,11)["recovered"])

    def test_day_window_retains_an_entire_midnight_chain(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            store=Store(root)
            today=date(2026,12,7)
            midnight=datetime.combine(today,time()).timestamp()
            for id, offset in (("history",-4000),("first",-200),("second",-100),("third",2),("fourth",104)):
                seed_recording(store,id,midnight+offset,words="Synthetic spoken phrase")
            with TestClient(create_app(root),base_url=ORIGIN) as client:
                groups=client.get(f"/api/conversations/{DEVICE}",params={"day":today.isoformat()}).json()["items"]
                self.assertEqual([[rec["recording_id"] for rec in g["recordings"]] for g in groups],
                                 [["first","second","third","fourth"]])
                raw=client.get(f"/api/conversations/{DEVICE}",params={"day":today.isoformat(),"view":"raw"}).json()["items"]
                self.assertEqual({rec["recording_id"] for rec in raw},{"third","fourth"})

    def test_day_filters_timeline_decisions_and_source_bytes(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            store=Store(root)
            today=date(2026,12,7)
            midnight=datetime.combine(today,time()).timestamp()
            source=seed_recording(store,"boundary",midnight-2,5,words="Prepare the synthetic checklist")
            seed_recording(store,"silent",midnight+3600)
            seed_recording(store,"queued",midnight+5400)
            with store.connect() as db:
                db.execute("UPDATE recordings SET done_revision=0,result_engine=NULL WHERE recording_id='queued'")
            next_source=seed_recording(store,"followup",midnight+7200,5,words="Send the synthetic plan",speaker="Anthony")
            seed_recording(store,"foreign",midnight+7200,device="different")
            add_approvals(root,[source,next_source],midnight+7400)
            preserved={p:p.read_bytes() for directory in (root/"segments",root/"processed")
                       for p in directory.rglob("*") if p.is_file()}
            with TestClient(create_app(root),base_url=ORIGIN) as client:
                def day(when):
                    return client.get(f"/api/day/{DEVICE}", params={"day":when.isoformat()}).json()

                yesterday=day(today-timedelta(days=1))
                result=day(today)
                def badge_count(device=DEVICE):
                    response = client.get("/api/status", params={"device": device})
                    self.assertEqual(response.status_code, 200)
                    return response.json()["pending_approvals"]

                self.assertEqual(badge_count(), 2)
                self.assertEqual(badge_count("different"), 0)
                self.assertEqual(yesterday["approval_count"],1)
                self.assertEqual(result["approval_count"],1)
                self.assertEqual(yesterday["speech_blocks"][0]["end"],midnight)
                self.assertEqual(result["speech_blocks"][0]["start"],midnight)
                self.assertNotIn("silent",{block["recording"] for block in result["speech_blocks"]})
                empty=day(today-timedelta(days=5))
                self.assertEqual((empty["conversation_count"],empty["speech_blocks"],empty["approvals"]),(0,[],[]))
                endpoint=f"/api/conversations/{DEVICE}?day={today.isoformat()}"
                with_speech=client.get(endpoint).json()["items"]
                self.assertEqual({r["id"] for r in with_speech},{"boundary","followup","queued"})
                self.assertEqual(next(r["speakers"] for r in with_speech if r["id"]=="boundary"),["Speaker 1"])
                self.assertEqual(len(client.get(endpoint+"&filter=all").json()["items"]),4)
                self.assertEqual(len(client.get(endpoint+"&filter=review").json()["items"]),2)
                raw=client.get(endpoint+"&view=raw&filter=all").json()["items"]
                processing=next(row for row in raw if row["recording_id"]=="queued")
                self.assertTrue(processing["processing"])
                self.assertEqual(client.get("/api/overview").json()["recordings"],[])
                self.assertTrue(client.get("/api/overview?page=1").json()["recordings"])
                self.assertNotIn("foreign",{r["recording_id"] for r in raw})
                decisions = (("keep",yesterday["approvals"][0]),("dismiss",result["approvals"][0]))
                for remaining, (action, item) in zip((1, 0), decisions):
                    url=f"/api/inbox/{DEVICE}/{item['window']}/{item['id']}"
                    response=client.put(url,headers=HEADERS,json={"action":action,"version":item["version"]})
                    self.assertEqual(response.status_code,200,response.json())
                    self.assertEqual(badge_count(), remaining)
                self.assertEqual(day(today)["approval_count"],0)
                self.assertEqual(day(today-timedelta(days=1))["approval_count"],0)
            with closing(sqlite3.connect(root/"after-dock.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT action FROM inbox_audit ORDER BY rowid").fetchall(),
                                 [("keep",),("dismiss",)])
            self.assertEqual({p:p.read_bytes() for p in preserved},preserved)


if __name__ == "__main__":
    unittest.main()
