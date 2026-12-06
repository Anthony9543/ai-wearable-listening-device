"""Synthetic preview isolation and negative speaker confirmation checks."""
import json
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from fastapi.testclient import TestClient
from after_dock import run_pass
from dashboard import create_app
from fake_device import segment
from protocol import parse_metadata
from review_inbox import current_recordings
from hermes_handoff import make_snapshot
from speaker_feedback_smoke import seed, DEVICE, SPANS, HEADERS, ORIGIN
from speaker_labels import SpeakerLabeler, Turn, RATE, unit
from storage import Store, confirmed_speaker_rows, speaker_feedback_hash, stable_id
from worker import analyze_segment, run_worker


def check_launcher(root):
    model = root / "local-model"
    model.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json"):
        (model / name).touch()
    argv = ["worker", "--data-dir", str(root), "--model-dir", str(model), "--once"]
    with patch.object(sys, "argv", argv), patch("worker.load_model") as main, \
         patch("faster_whisper.WhisperModel") as preview, patch("worker.work_once", return_value=False) as run:
        run_worker()
    main.assert_called_once_with(model, 2, "cpu")
    preview.assert_called_once_with(str(model.resolve()), device="cpu", compute_type="int8",
                                    cpu_threads=1, local_files_only=True, num_workers=1)
    assert run.call_args.args[2] is main.return_value
    assert run.call_args.kwargs["hybrid_model"] is preview.return_value


def check(root):
    check_launcher(root)
    store=Store(root)
    seed(store,"fixture",1000)
    seed(store,"preview",1000)
    with store.connect() as db:
        db.execute("UPDATE recordings SET result_engine='speech-preview' WHERE recording_id='preview'")
    in_memory=lambda *_: (1.,.5,"[]","silero","test","speech","[]","en")
    pcm,raw=segment("codec-source",device=DEVICE,complete=False)
    store.put(parse_metadata(raw),raw,pcm)
    receipt=stable_id(DEVICE,"codec-source",0)
    with patch("worker.analyze",side_effect=in_memory) as analyze:
        analyze_segment(store,DEVICE,receipt,object(),{},preview=True)
        analyze_segment(store,DEVICE,receipt,object(),{})
        analyze_segment(store,DEVICE,receipt,object(),{})
        assert analyze.call_count==2
    mark=SPANS[0]
    with TestClient(create_app(root),base_url=ORIGIN) as client:
        prefix=f"/api/recordings/{DEVICE}"
        blocked=client.put(prefix+"/preview/speaker-feedback",headers=HEADERS,json=mark)
        assert blocked.status_code==409
        assert client.get(prefix+"/preview/transcript").json()["provisional"]
        assert not client.get(f"/api/moments/{DEVICE}").json()["items"]
        personal = client.get(f"/api/search/{DEVICE}", params={"mine": True}).json()["matches"]
        assert all(span["recording_id"] != "preview" for span in personal)
        path=prefix+"/fixture/speaker-feedback"
        assert client.put(path,headers=HEADERS,json=mark).status_code==200
        def feedback():
            with store.connect() as db:
                return speaker_feedback_hash(confirmed_speaker_rows(db,DEVICE,"other"))
        old_hash=feedback()
        response=client.put(path,headers=HEADERS,json={**mark,"negative":True})
        assert response.status_code==200
        result=client.get(prefix+"/fixture/transcript").json()
        assert not result["annotation"]["anthony_passages"]
        assert result["spans"][0]["speaker_source"]=="owner_negative" and not result["spans"][0]["is_anthony"]
        assert old_hash!=feedback()
        assert client.put(path,headers=HEADERS,json={**mark,"negative":True,"confirmed":False}).status_code==200
        assert client.put(path,headers=HEADERS,json=mark).status_code==200
        assert client.post(prefix+"/codec-source/rerun",headers=HEADERS).status_code==200

    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM segment_speech").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM segment_speech_preview").fetchone()[0]==0
        current = current_recordings(db,DEVICE)
        assert "preview" not in current
        proposal = {"kind":"follow_up","title":"Synthetic promise","detail":"Synthetic draft","uncertainty":None,
                    "sources":[{"recording":"preview","device":DEVICE,"revision":1,
                    "artifact":"processed/preview/fixture.json","direct":True,"speaker":"Anthony",
                    "text":"I will send the synthetic outline.","start_s":0,"end_s":1}]}
        assert make_snapshot({"kind":"dock","state":"kept","proposal":json.dumps(proposal),
                              "edited_text":None},current,ORIGIN) is None
    calls=[]
    def extract(spans,_):
        calls.append(spans[0]["recording"])
        return {"summary":"","proposals":[]}
    run_pass(root,"test",0,extract,lambda *_:None)
    assert "preview" not in calls
    enrollment = root/"synthetic-enrollment.npy"
    np.save(enrollment,unit([1,0]))
    before=enrollment.read_bytes()
    labeler=SpeakerLabeler.__new__(SpeakerLabeler)
    labeler.reference=np.load(enrollment)
    labeler.feedback_reference=None
    labeler.threshold=.55
    miss=unit([.6,.8])
    truth=unit([.99,.05])
    labeler.embedder=SimpleNamespace(embedding=lambda audio: miss if np.mean(audio)>0 else truth)
    turn=Turn(0,1.5,0)
    labeler.negative_reference=labeler.coherent_reference([("one",miss)]*4)
    assert labeler.score_turn(np.ones(2*RATE),turn,[turn])>=.55
    labeler.negative_reference=labeler.coherent_reference([("one",miss)]*3+[("two",miss)]*3)
    assert labeler.score_turn(np.ones(2*RATE),turn,[turn])<.55
    assert labeler.score_turn(-np.ones(2*RATE),turn,[turn])>=.55
    assert enrollment.read_bytes()==before
    print("PASS separate preview/final inference and clearing, preview exclusions, latest mark, hash and negative scoring")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as d:
        check(Path(d))
