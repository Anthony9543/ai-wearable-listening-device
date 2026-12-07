"""Exercise speaker confirmation and bounded adaptation with synthetic local data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

from fastapi.testclient import TestClient
import numpy as np

from dashboard import create_app, transcript
from speaker_labels import RATE, SpeakerLabeler, Turn, unit
from storage import Store


DEVICE = "synthetic-device"
ORIGIN = "http://127.0.0.1:8766"
HEADERS = {"Origin": ORIGIN, "X-Wearable-Dashboard": "1"}
SPANS = [{"start_s": i * 2.0, "end_s": i * 2.0 + 1.5, "text": f"Sample {i}."}
         for i in range(3)]


class SyntheticEmbedder:
    def embedding(self, audio):
        return unit([0.51, 0.86]) if np.mean(audio) > 0 else unit([0.49, -0.872])


def seed(store, recording, amplitude):
    folder = store.root / "processed" / recording
    folder.mkdir(parents=True)
    artifact = folder / "fixture.json"
    artifact.write_text(json.dumps({"wav_file": "fixture.wav",
        "speaker_turns": [{"start_s":0,"end_s":6,"cluster":0}], "utterances": [
        {**span, "speaker": "Unknown", "speaker_score": None} for span in SPANS
    ]}), encoding="utf-8")
    with wave.open(str(folder / "fixture.wav"), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(np.full(RATE * 6, amplitude, dtype="<i2").tobytes())
    with store.connect() as db:
        db.execute("""INSERT INTO recordings(device_id,recording_id,revision,changed_at,done_revision,
                      result_path,result_engine) VALUES (?,?,1,1,1,?,'faster-whisper')""",
                   (DEVICE, recording, artifact.relative_to(store.root).as_posix()))


def run(root):
    store = Store(root)
    for recording, amplitude in (("one", 1000), ("two", 1000), ("other", -1000), ("fresh", 1000)):
        seed(store, recording, amplitude)
    labeler = SpeakerLabeler.__new__(SpeakerLabeler)
    labeler.embedder = SyntheticEmbedder()
    labeler.reference = unit([1, 0])
    labeler.threshold = 0.55
    labeler.short_reference = None
    labeler.feedback_cache = {}

    def url(recording, endpoint):
        return f"/api/recordings/{DEVICE}/{recording}/{endpoint}"

    def classify(amplitude, speaker="Unknown", turns=()):
        passage = {**SPANS[0], "speaker": speaker, "words": [{}]}
        labeler.refine_passages(np.full(RATE * 2, amplitude), [passage], turns)
        return passage

    for engine, provisional, speaker, expected in (
        ("speech-preview", False, None, "Unknown"),
        ("faster-whisper", False, None, "Speaker 1"),
        ("faster-whisper", True, None, "Unknown"),
        ("speech-preview", True, "Other 1", "Other 1"),
    ):
        fixture = root / f"unlabeled-{engine}-{provisional}-{speaker}.json"
        fixture.write_text(json.dumps({"provisional": provisional,
                                       "utterances": [{**SPANS[0], "speaker": speaker}]}), encoding="utf-8")
        row = {"result_path": fixture.name, "result_engine": engine}
        assert transcript(store, row, {})[0]["speaker"] == expected, (engine, provisional, expected)

    with TestClient(create_app(root), base_url=ORIGIN) as client:
        path = url("one", "speaker-feedback")
        assert client.put(path, json=SPANS[0]).status_code == 403
        assert client.put(path, headers=HEADERS, json={**SPANS[0], "text": "Stale."}).status_code == 409
        labeler.use_confirmed_feedback(store, DEVICE, "fresh")
        assert classify(1)["speaker"] == "Unknown"
        for recording in ("one", "two", "other"):
            for span in SPANS:
                client.put(url(recording, "speaker-feedback"), headers=HEADERS, json=span).raise_for_status()
        client.put(path, headers=HEADERS, json=SPANS[0]).raise_for_status()
        result = client.get(url("one", "transcript")).json()
        assert len(result["annotation"]["anthony_passages"]) == 3
        assert all(span["speaker_source"] == "owner_confirmed" for span in result["spans"])
        labeler.use_confirmed_feedback(store, DEVICE, "one")
        assert labeler.feedback_reference is None
        labeler.use_confirmed_feedback(store, DEVICE, "fresh")
        assert classify(1)["speaker_source"] == "confirmed_feedback"
        assert classify(-1)["speaker"] == "Unknown"
        artifact = root / "processed" / "fresh" / "fixture.json"
        artifact.write_text(json.dumps({**json.loads(artifact.read_text(encoding="utf-8")),
                                       "speaker_feedback_hash": labeler.feedback_hash}), encoding="utf-8")
        assert not client.get(url("fresh", "transcript")).json()["speaker_feedback_stale"]
        saved_artifact = json.loads(artifact.read_text(encoding="utf-8"))
        artifact.write_text(json.dumps({**saved_artifact, "speaker_feedback_hash": "legacy-hash"}), encoding="utf-8")
        assert not client.get(url("fresh", "transcript")).json()["speaker_feedback_stale"]
        artifact.write_text(json.dumps(saved_artifact), encoding="utf-8")
        other = Turn(0, 1.5, 1, "Other 1")
        assert classify(1, turns=[other])["speaker"] == "Unknown"
        assert classify(1, "Other 1", [other])["speaker"] == "Other 1"
        for span in SPANS[:2]:
            client.put(path, headers=HEADERS, json={**span, "confirmed": False}).raise_for_status()
        assert client.get(url("fresh", "transcript")).json()["speaker_feedback_stale"]
        labeler.use_confirmed_feedback(store, DEVICE, "fresh")
        assert labeler.feedback_reference is None
        client.put(path, headers=HEADERS, json=SPANS[0]).raise_for_status()
        labeler.use_confirmed_feedback(store, DEVICE, "fresh")
        assert labeler.feedback_reference is not None
        with store.connect() as db:
            db.execute("INSERT INTO pruned_audio(device_id,recording_id) VALUES (?,?)", (DEVICE, "two"))
        labeler.use_confirmed_feedback(store, DEVICE, "fresh")
        assert labeler.feedback_reference is None


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
    print("PASS: confirmation, undo, enrollment guard, held-out adaptation, and retention")
