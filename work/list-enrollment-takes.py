"""List a device's microphone takes received since a given Unix timestamp."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("since", type=int)
    parser.add_argument("--device", required=True)
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent / "wearable-data")
    args = parser.parse_args()
    root = args.data_dir.resolve()
    uri = (root / "intake.sqlite3").as_uri() + "?mode=ro"
    output = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute(
            """SELECT r.recording_id, r.revision, r.done_revision, r.result_path,
                      max(s.ingested_at) AS received
               FROM recordings r JOIN segments s USING (device_id, recording_id)
               WHERE r.device_id = ? AND r.recording_id LIKE 'mic-%'
                 AND NOT EXISTS (SELECT 1 FROM deleted_recordings d
                     WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id)
               GROUP BY r.recording_id
               HAVING max(s.ingested_at) >= ?
               ORDER BY received""", (args.device, args.since),
        ):
            wav = None
            if row["result_path"] and row["done_revision"] == row["revision"]:
                result = root / row["result_path"]
                metadata = json.loads(result.read_text(encoding="utf-8"))
                audio = result.with_name(metadata["wav_file"])
                if audio.is_file():
                    wav = str(audio)
            segments = [dict(part) for part in db.execute(
                """SELECT segment_seq, receipt_id, pcm_bytes FROM segments
                   WHERE device_id = ? AND recording_id = ?
                   ORDER BY segment_seq""", (args.device, row["recording_id"]),
            )]
            output.append({"recording_id": row["recording_id"], "segments": segments,
                           "received": datetime.fromtimestamp(row["received"]).astimezone().isoformat(),
                           "wav": wav})
    print(json.dumps(output))


if __name__ == "__main__":
    main()
