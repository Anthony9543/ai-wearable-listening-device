"""Stitch and transcribe recordings from the independent intake queue."""
import argparse
from contextlib import contextmanager
import json
import logging
import msvcrt
import os
from pathlib import Path
import time
import wave

from protocol import RATE, SAMPLE_BYTES
from storage import Store, durable_write, file_lock, publish, stable_id, sync_file
from moments import load_rules, select_moments

LOG = logging.getLogger("wearable.worker")


@contextmanager
def single_worker(path):
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SystemExit("A worker already owns this data directory") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def next_job(store, settle, real_model, queue_grace=120):
    now = time.time()
    with store.connect() as connection:
        connection.execute("BEGIN")
        # With unique nonnegative sequences, max(seq) == count - 1 means exactly 0..max.
        job = connection.execute(
            """SELECT r.device_id, r.recording_id, r.revision, r.work_epoch FROM recordings AS r
               LEFT JOIN device_status d ON d.device_id=r.device_id
               WHERE (r.revision > r.done_revision OR (? AND r.result_engine = 'stub'))
                 AND (SELECT paused FROM worker_control WHERE id=1)=0
                 AND NOT EXISTS (SELECT 1 FROM deleted_recordings d
                     WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id)
                 AND NOT EXISTS (SELECT 1 FROM pruned_audio p
                     WHERE p.device_id=r.device_id AND p.recording_id=r.recording_id)
                 AND r.changed_at <= ? AND r.retry_after <= ?
                 AND ((r.done_revision=0 AND r.result_path IS NOT NULL)
                   OR EXISTS (SELECT 1 FROM segments s WHERE s.device_id=r.device_id
                       AND s.recording_id=r.recording_id AND s.complete=0)
                   OR (d.seen_at>=r.changed_at AND json_extract(d.payload,'$.queue_count')=0)
                   OR r.changed_at<=?)
                 AND (r.changed_at<=? OR r.revision - 1 = (SELECT MAX(s.segment_seq) FROM segments AS s
                     WHERE s.device_id = r.device_id AND s.recording_id = r.recording_id))
               ORDER BY r.changed_at, r.device_id, r.recording_id LIMIT 1""",
            (real_model, now - settle, now, now - queue_grace, now - queue_grace),
        ).fetchone()
        if job is None:
            return None
        segments = connection.execute(
            """SELECT receipt_id, segment_seq, pcm_bytes, complete FROM segments
               WHERE device_id = ? AND recording_id = ? ORDER BY segment_seq""",
            (job["device_id"], job["recording_id"]),
        ).fetchall()
    return job, segments


def segment_gaps(segments):
    gaps = []
    next_seq = samples = 0
    for segment in segments:
        seq = segment["segment_seq"]
        if seq > next_seq:
            gaps.append({"first_missing_seq": next_seq, "last_missing_seq": seq - 1,
                         "audio_offset_s": samples / RATE})
        next_seq = seq + 1
        samples += segment["pcm_bytes"] // SAMPLE_BYTES
    return gaps


def stitch(store, segments, destination):
    temporary = destination.with_suffix(".wav.tmp")
    total_bytes = sum(row["pcm_bytes"] for row in segments)
    # RIFF and faster-whisper need a processable local file. Split very long sessions
    # into separate recording IDs in firmware before reaching 2 GiB of raw PCM.
    if total_bytes >= 2**31:
        raise ValueError("Recording exceeds the 2 GiB worker limit")
    with temporary.open("wb") as handle:
        with wave.open(handle, "wb") as wav:
            wav.setparams((1, SAMPLE_BYTES, RATE, total_bytes // SAMPLE_BYTES, "NONE", "not compressed"))
            for segment in segments:
                source = store.segments / f"{segment['receipt_id']}.pcm"
                with source.open("rb") as pcm:
                    if os.fstat(pcm.fileno()).st_size != segment["pcm_bytes"]:
                        raise ValueError("Stored PCM length changed")
                    while chunk := pcm.read(1024 * 1024):
                        wav.writeframesraw(chunk)
        sync_file(handle)
    publish(temporary, destination)


def load_model(model_dir, cpu_threads, device="cpu"):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    model_dir = model_dir.resolve()
    required = ("model.bin", "config.json", "tokenizer.json")
    if not model_dir.is_dir() or not all((model_dir / name).is_file() for name in required):
        raise SystemExit("--model-dir must contain a local CTranslate2 model and tokenizer")
    from faster_whisper import WhisperModel

    return WhisperModel(
        str(model_dir), device=device, compute_type="float16" if device == "cuda" else "int8", cpu_threads=cpu_threads,
        local_files_only=True,
    )


def transcribe(model, wav_path, labeler=None):
    if model is None:
        return {"engine": "stub", "language": None, "utterances": []}
    spans, info = model.transcribe(str(wav_path), beam_size=1, vad_filter=True, word_timestamps=labeler is not None)
    utterances = []
    for span in spans:
        utterance = {"start_s": span.start, "end_s": span.end, "text": span.text.strip()}
        if labeler is not None:
            utterance["words"] = [{"start_s": w.start, "end_s": w.end, "text": w.word} for w in span.words or []]
        utterances.append(utterance)
    transcript = {"engine": "faster-whisper", "language": info.language, "utterances": utterances}
    if labeler is not None:
        from dataclasses import asdict
        from speaker_labels import label_words, read_audio

        audio = read_audio(wav_path)
        started = time.monotonic()
        turns = labeler.turns(audio) if utterances else []
        passages = label_words(utterances, turns)
        labeler.refine_passages(audio, passages, turns)
        transcript.update(
            utterances=passages,
            speaker_threshold=labeler.threshold,
            speaker_cluster_threshold=labeler.cluster_threshold,
            speaker_turns=[asdict(turn) for turn in turns],
        )
        LOG.info("Speaker labeling took %.2f seconds (%d turns)", time.monotonic() - started, len(turns))
    return transcript


def process(store, job, segments, model, labeler=None, rules=None):
    device, recording, revision, epoch = tuple(job)
    folder = store.root / "processed" / stable_id(device, recording)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = f"r{revision}" if epoch == 0 else f"r{revision}-run{epoch}"
    wav = folder / f"{prefix}.wav"
    engine = "stub" if model is None else "faster-whisper"
    artifact = folder / f"{prefix}.{engine}.json"
    stitch(store, segments, wav)
    if labeler is not None and model is not None and labeler.adapt_confirmed_speaker:
        labeler.use_confirmed_feedback(store, device, recording)
    transcript = transcribe(model, wav, labeler)
    if labeler is not None and labeler.feedback_hash is not None:
        transcript["speaker_feedback_hash"] = labeler.feedback_hash
    transcript["moments"] = select_moments(transcript["utterances"], rules if rules is not None else load_rules())
    # Local Qwen may later turn utterances into data-only proposals.
    result = {
        "trust": "untrusted_observation",
        "device_id": device, "recording_id": recording, "revision": revision,
        "truncated_final": not segments[-1]["complete"],
        "gaps": segment_gaps(segments),
        "segments": [dict(row) for row in segments],
        "wav_file": wav.name, **transcript,
    }
    durable_write(artifact, (json.dumps(result, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    with store.connect() as connection:
        connection.execute(
            """UPDATE recordings SET done_revision = ?, result_path = ?, result_engine = ?,
                      retry_after = 0, last_error = NULL
               WHERE device_id = ? AND recording_id = ? AND revision = ? AND work_epoch = ?""",
            (revision, artifact.relative_to(store.root).as_posix(), engine, device, recording, revision, epoch),
        )


def work_once(store, settle, model, labeler=None, *, queue_grace=120, rules=None):
    with file_lock(store.root / "recording-edit.lock"):
        job = next_job(store, settle, model is not None, queue_grace)
        if job is None:
            return False
        row, segments = job
        try:
            process(store, row, segments, model, labeler, rules)
            LOG.info("Processed revision %d (%d segments)", row["revision"], len(segments))
        except Exception as exc:
            name = type(exc).__name__
            LOG.error("Recording processing failed (%s); retry in 30 seconds", name)
            with store.connect() as connection:
                connection.execute(
                    """UPDATE recordings SET retry_after = ?, last_error = ?
                       WHERE device_id = ? AND recording_id = ? AND revision = ? AND work_epoch = ?""",
                    (time.time() + 30, name, *tuple(row)),
                )
            raise RuntimeError("Processing failed") from exc
        return True


def run_worker():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--model-dir", type=Path, help="Local faster-whisper model. Omit for stub mode")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--moment-rules", type=Path, help="Local JSON keyword rules")
    parser.add_argument("--speaker-labels", action="store_true", help="Diarize and label against the local voiceprint")
    parser.add_argument("--adapt-confirmed-speaker", action="store_true", help="Opt in to learning from confirmed passages")
    parser.add_argument("--speaker-model-dir", type=Path, help="Local directory with embedding.onnx and segmentation.onnx")
    parser.add_argument("--speaker-threshold", type=float, help="Minimum Anthony cosine score (default 0.55)")
    parser.add_argument("--speaker-cluster-threshold", type=float, default=0.5,
                        help="Clustering distance cutoff for speaker diarization (default 0.5)")
    parser.add_argument("--cpu-threads", type=int, default=2)
    parser.add_argument("--settle-seconds", type=float, default=10)
    parser.add_argument("--queue-grace-seconds", type=float, default=120,
                        help="Wait for late segments before processing a partial or still-queued recording")
    parser.add_argument("--once", action="store_true", help="Drain currently ready jobs and exit")
    args = parser.parse_args()
    if args.cpu_threads < 1 or any(not 0 <= value < float("inf") for value in (args.settle_seconds, args.queue_grace_seconds)):
        parser.error("Use positive CPU threads and finite, nonnegative queue intervals")
    try:
        rules = load_rules(args.moment_rules)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"Invalid moment rules: {exc}")
    logging.basicConfig(level=logging.INFO)
    labeler = None
    if args.adapt_confirmed_speaker and not args.speaker_labels:
        parser.error("--adapt-confirmed-speaker requires --speaker-labels")
    if args.speaker_labels:
        if not args.model_dir:
            parser.error("--speaker-labels requires --model-dir")
        from speaker_labels import DEFAULT_THRESHOLD, MODEL_DIR, VOICEPRINT, SpeakerLabeler

        threshold = DEFAULT_THRESHOLD if args.speaker_threshold is None else args.speaker_threshold
        try:
            labeler = SpeakerLabeler(args.speaker_model_dir or MODEL_DIR, VOICEPRINT, threshold, args.cpu_threads,
                                    cluster_threshold=args.speaker_cluster_threshold)
            labeler.adapt_confirmed_speaker = args.adapt_confirmed_speaker
        except ImportError:
            parser.error("Install the optional speaker requirements first")
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
    store = Store(args.data_dir)
    with single_worker(store.root / "worker.lock"):
        model = load_model(args.model_dir, args.cpu_threads, args.device) if args.model_dir else None
        while True:
            try:
                if work_once(store, args.settle_seconds, model, labeler, queue_grace=args.queue_grace_seconds, rules=rules):
                    continue
            except RuntimeError:
                if args.once:
                    raise SystemExit(1) from None
            except OSError:
                if args.once:
                    raise SystemExit("Recording files are busy") from None
            else:
                if args.once:
                    break
            time.sleep(1)


def main():
    try:
        run_worker()
    except SystemExit as exc:
        if exc.code:
            LOG.error("Worker exited with %s", exc)
        raise
    except Exception:
        LOG.exception("Worker failed")
        raise


if __name__ == "__main__":
    main()

