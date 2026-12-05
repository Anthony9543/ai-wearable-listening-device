"""Add a local short-turn profile from owner-confirmed passages in selected takes."""
import argparse
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "outputs"))
from dashboard import passage_matches
from speaker_labels import (DEFAULT_THRESHOLD, MIN_CONFIRMED_EXAMPLES, MODEL_DIR, RATE, SHORT_MATCH_MAX_BOOST,
                            VOICEPRINT, Embedder, cosine, fingerprint_file, read_audio,
                            short_profile_path, unit)
from storage import durable_write, file_lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording_ids", nargs="+")
    parser.add_argument("--device", required=True, help="Enrolled device ID")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "work/wearable-data")
    parser.add_argument("--speaker-model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--voiceprint", type=Path, default=VOICEPRINT)
    parser.add_argument("--write", action="store_true", help="Persist the local tuning after reviewing dry-run output")
    args = parser.parse_args()
    root = args.data_dir.resolve()
    uri = (root / "intake.sqlite3").as_uri() + "?mode=ro"
    embedder = Embedder(args.speaker_model_dir)
    with file_lock(args.voiceprint.with_suffix(".lock")), closing(sqlite3.connect(uri, uri=True)) as db:
        target = short_profile_path(args.voiceprint)
        if target.is_file():
            with np.load(target, allow_pickle=False) as profile:
                if "confirmed_examples" not in profile:
                    print("The worker ignores the existing short-turn profile because it has no confirmed_examples.",
                          file=sys.stderr)
        primary = embedder.load_voiceprint(args.voiceprint)
        examples, other_checks = [], []
        for recording in dict.fromkeys(args.recording_ids):
            row = db.execute(
                """SELECT result_path, payload FROM recordings JOIN recording_annotations USING(device_id,recording_id)
                   WHERE device_id=? AND recording_id=? AND done_revision=revision
                   AND NOT EXISTS (SELECT 1 FROM deleted_recordings d WHERE d.device_id=recordings.device_id
                                   AND d.recording_id=recordings.recording_id)""", (args.device, recording),
            ).fetchone()
            if not row or not row[0]:
                raise SystemExit("A selected take has no current annotated transcript")
            artifact = root / row[0]
            transcript = json.loads(artifact.read_text(encoding="utf-8"))
            confirmed = json.loads(row[1]).get("anthony_passages", ())
            audio = read_audio(artifact.with_name(transcript["wav_file"]))
            for span in transcript["utterances"]:
                start, end = span["start_s"], span["end_s"]
                if not 1 <= end - start <= 2.5:
                    continue
                if any(passage_matches(span, p) for p in confirmed):
                    examples.append(embedder.embedding(audio[round(start * RATE):round(end * RATE)]))
                elif span.get("speaker", "").startswith("Other "):
                    other_checks.append(embedder.embedding(audio[round(start * RATE):round(end * RATE)]))
        if len(examples) < MIN_CONFIRMED_EXAMPLES:
            raise SystemExit(f"At least {MIN_CONFIRMED_EXAMPLES} confirmed short passages are needed")
        reference = unit(np.mean(examples, axis=0))

        def score(vector, candidate):
            prior = cosine(vector, primary)
            return prior, max(prior, min(cosine(vector, candidate), prior + SHORT_MATCH_MAX_BOOST))

        print("Confirmed short passages, original score -> held-out score:")
        held_out = []
        for index, vector in enumerate(examples):
            before, after = score(vector, unit(np.mean(examples[:index] + examples[index+1:], axis=0)))
            held_out.append(after)
            print(f"{before:.3f} -> {after:.3f}")
        print("Other-speaker checks, original score -> tuned score:")
        checked = [score(vector, reference) for vector in other_checks]
        for before, after in checked:
            print(f"{before:.3f} -> {after:.3f}")
        if args.write:
            if (min(held_out) < DEFAULT_THRESHOLD or not checked or
                    any(after >= DEFAULT_THRESHOLD > before for before, after in checked)):
                raise SystemExit("The checked examples do not support saving this adjustment")
            data = io.BytesIO()
            np.savez(data, vector=reference, enrollment=fingerprint_file(args.voiceprint),
                     model=fingerprint_file(args.speaker_model_dir / "embedding.onnx"),
                     confirmed_examples=len(examples))
            durable_write(target, data.getvalue())
            print(f"Saved local short-turn profile: {target}")


if __name__ == "__main__":
    main()
