"""Stitch and transcribe recordings from the independent intake queue."""
import argparse
import ctypes
from contextlib import contextmanager
from functools import partial
import json
import logging
import msvcrt
import os
from pathlib import Path
import time
import wave

from protocol import RATE, SAMPLE_BYTES
from storage import Store, durable_write, file_lock, publish, stable_id, sync_file
from device_control import latest
from speech_filter import analyze, assemble
from moments import load_rules, select_moments

LOG = logging.getLogger("wearable.worker")


def lower_worker_priority():
    if os.name != 'nt':
        return
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    if not kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000):
        LOG.warning("Could not set below-normal transcription process priority")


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


def next_job(store, settle, real_model, queue_grace=120, preview=False):
    now = time.time()
    with store.connect() as connection:
        connection.execute("BEGIN")
        # With unique nonnegative sequences, max(seq) == count - 1 means exactly 0..max.
        job = connection.execute(
            """SELECT r.device_id, r.recording_id, r.revision, r.work_epoch FROM recordings AS r
               LEFT JOIN device_status d ON d.device_id=r.device_id
               WHERE (r.revision > r.done_revision OR (? AND r.result_engine IN ('stub','speech-preview')))
                 AND (SELECT paused FROM worker_control WHERE id=1)=0
                 AND NOT EXISTS (SELECT 1 FROM deleted_recordings d
                     WHERE d.device_id=r.device_id AND d.recording_id=r.recording_id)
                 AND NOT EXISTS (SELECT 1 FROM pruned_audio p
                     WHERE p.device_id=r.device_id AND p.recording_id=r.recording_id)
                 AND (NOT ? OR (EXISTS (
                      SELECT 1 FROM segments s JOIN segment_speech_preview v USING(receipt_id)
                      WHERE s.device_id=r.device_id AND s.recording_id=r.recording_id AND s.speech_score>=5
                        AND v.utterances<>'[]') AND NOT EXISTS (
                      SELECT 1 FROM segments s WHERE s.device_id=r.device_id AND s.recording_id=r.recording_id
                        AND s.speech_score>=5 AND NOT EXISTS(SELECT 1 FROM segment_speech_preview v WHERE v.receipt_id=s.receipt_id))))
                 AND r.changed_at <= ? AND r.retry_after <= ?
                 AND (NOT EXISTS (SELECT 1 FROM segments s WHERE s.device_id=r.device_id
                       AND s.recording_id=r.recording_id AND s.recording_end_seq IS NOT NULL)
                      OR r.revision=(SELECT MAX(s.recording_end_seq)+1 FROM segments s WHERE s.device_id=r.device_id
                       AND s.recording_id=r.recording_id)
                      OR (r.changed_at<=? AND d.seen_at>=r.changed_at AND (
                          json_extract(d.payload,'$.queue_count')=0 OR
                          json_extract(d.payload,'$.terminal_recording')=r.recording_id)))
                 AND ((r.done_revision=0 AND r.result_path IS NOT NULL)
                   OR EXISTS (SELECT 1 FROM segments s WHERE s.device_id=r.device_id
                       AND s.recording_id=r.recording_id AND (s.complete=0 OR s.recording_end_seq IS NOT NULL))
                   OR (d.seen_at>=r.changed_at AND json_extract(d.payload,'$.queue_count')=0)
                   OR r.changed_at<=?)
                 AND (r.changed_at<=? OR r.revision - 1 = (SELECT MAX(s.segment_seq) FROM segments AS s
                     WHERE s.device_id = r.device_id AND s.recording_id = r.recording_id))
               ORDER BY r.changed_at, r.device_id, r.recording_id LIMIT 1""",
            (real_model and not preview, preview, now - settle, now, now - queue_grace, now - queue_grace, now - queue_grace),
        ).fetchone()
        if job is None:
            return None
        segments = connection.execute(
            """SELECT receipt_id, segment_seq, pcm_bytes, complete, recording_end_seq, speech_score FROM segments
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
    last = segments[-1]['recording_end_seq'] if segments and 'recording_end_seq' in segments[-1].keys() else None
    if last is not None and next_seq <= last:
        gaps.append({'first_missing_seq': next_seq, 'last_missing_seq': last, 'audio_offset_s': samples / RATE})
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
        local_files_only=True, num_workers=1,
    )


# The deployed CUDA launcher overrides load_model for the main model only.
load_preview_model = partial(load_model, cpu_threads=1, device="cpu")


class AnalysisSuperseded(Exception):
    pass


def analyze_segment(store, device, receipt, model, vad, *, preview=False):
    table = 'segment_speech_preview' if preview else 'segment_speech'
    with store.connect() as db:
        cached = db.execute(f"SELECT * FROM {table} WHERE receipt_id=?", (receipt,)).fetchone()
        if cached is not None:
            return cached
        meta = json.loads((store.segments / f"{receipt}.json").read_text(encoding="utf-8"))
        settings = latest(db, device, meta.get("settings_revision") or 0)
        epoch = db.execute("SELECT work_epoch FROM recordings WHERE device_id=? AND recording_id=?",
                           (device, meta["recording_id"])).fetchone()[0]
    pcm = (store.segments / f"{receipt}.pcm").read_bytes()
    result = analyze(model, pcm, settings["voice_sensitivity"] if settings else 50, **vad)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT work_epoch FROM recordings WHERE device_id=? AND recording_id=?",
                             (device, meta["recording_id"])).fetchone()[0]
        if epoch != current:
            raise AnalysisSuperseded()
        db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?,?,?,?,?,?)", (receipt, *result))
        return db.execute(f"SELECT * FROM {table} WHERE receipt_id=?", (receipt,)).fetchone()


def next_analysis(store, priority_only=False):
    table = 'segment_speech_preview' if priority_only else 'segment_speech'
    with store.connect() as db:
        return db.execute(f'''SELECT s.device_id,s.receipt_id FROM segments s JOIN recordings r USING(device_id,recording_id)
            WHERE (r.revision>r.done_revision OR r.result_engine IN ('stub','speech-preview')) AND r.retry_after<=?
              AND (NOT ? OR s.speech_score>=5)
              AND (SELECT paused FROM worker_control WHERE id=1)=0
              AND NOT EXISTS (SELECT 1 FROM {table} v WHERE v.receipt_id=s.receipt_id)
              AND NOT EXISTS (SELECT 1 FROM deleted_recordings d WHERE d.device_id=s.device_id AND d.recording_id=s.recording_id)
              AND NOT EXISTS (SELECT 1 FROM pruned_audio p WHERE p.device_id=s.device_id AND p.recording_id=s.recording_id)
            ORDER BY s.ingested_at,s.segment_seq LIMIT 1''', (time.time(),priority_only)).fetchone()


def label_transcript(transcript, wav_path, labeler):
    utterances = transcript["utterances"]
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


def process(store, job, segments, model, labeler=None, rules=None, vad=None, preview=False):
    device, recording, revision, epoch = tuple(job)
    folder = store.root / "processed" / stable_id(device, recording)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = f"r{revision}" if epoch == 0 else f"r{revision}-run{epoch}"
    wav = folder / f"{prefix}.wav"
    engine = "stub" if model is None else "speech-preview" if preview else "faster-whisper"
    artifact = folder / f"{prefix}.{engine}.json"
    stitch(store, segments, wav)
    feedback_sampled_at = time.time()
    if labeler is not None and model is not None and labeler.adapt_confirmed_speaker:
        labeler.use_confirmed_feedback(store, device, recording)
    if model is None:
        transcript = {"engine": "stub", "language": None, "utterances": []}
    else:
        unavailable = dict(vad_decision="error", language=None, utterances="[]")
        analyses = [
            unavailable if preview and (row["speech_score"] or 0) < 5 else
            analyze_segment(store, device, row["receipt_id"], model, vad or {}, preview=preview) for row in segments
        ]
        transcript = label_transcript(assemble(segments, analyses), wav, labeler)
    if labeler is not None and labeler.feedback_hash is not None:
        transcript["speaker_feedback_hash"] = labeler.feedback_hash
        transcript["speaker_feedback_sampled_at"] = feedback_sampled_at
    transcript["moments"] = [] if preview else select_moments(transcript["utterances"], rules if rules is not None else load_rules())
    # Local Qwen may later turn utterances into data-only proposals.
    gaps = segment_gaps(segments)
    result = {
        "trust": "untrusted_observation",
        "device_id": device, "recording_id": recording, "revision": revision,
        "truncated_final": not segments[-1]["complete"],
        "gaps": gaps, "partial": bool(gaps), "provisional": preview,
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


def drain_active(store):
    now = time.time()
    with store.connect() as db:
        return bool(db.execute('''SELECT 1 FROM segments s LEFT JOIN device_status d USING(device_id)
            WHERE (d.seen_at>? AND json_extract(d.payload,'$.uploading')=1)
               OR (s.ingested_at>? AND (d.seen_at IS NULL OR d.seen_at<s.ingested_at
                   OR coalesce(json_extract(d.payload,'$.queue_count'),-1)!=0)) LIMIT 1''',
                               (now-90, now-5)).fetchone())


def work_once(store, settle, model, labeler=None, *, queue_grace=120, rules=None, vad=None, defer_during_drain=True, hybrid_model=None):
    preview = model is not None and defer_during_drain and drain_active(store)
    if preview:
        if hybrid_model is None:
            return False
        model, labeler = hybrid_model, None
    with file_lock(store.root / "recording-edit.lock"):
        segment = next_analysis(store, preview) if model is not None else None
        if segment is not None:
            try:
                analyze_segment(store, *tuple(segment), model, vad or {}, preview=preview)
            except AnalysisSuperseded:
                return True
            except Exception as exc:
                LOG.error("Segment processing failed (%s); retry in 30 seconds", type(exc).__name__)
                with store.connect() as db:
                    db.execute('''UPDATE recordings SET retry_after=?,last_error=? WHERE (device_id,recording_id)=
                        (SELECT device_id,recording_id FROM segments WHERE receipt_id=?)''',
                               (time.time() + 30, type(exc).__name__, segment["receipt_id"]))
                raise RuntimeError("Segment processing failed") from exc
        job = next_job(store, settle, model is not None, queue_grace, preview)
        if job is None:
            return segment is not None
        row, segments = job
        try:
            process(store, row, segments, model, labeler, rules, vad, preview)
            LOG.info("Processed revision %d (%d segments)", row["revision"], len(segments))
        except AnalysisSuperseded:
            return True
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
    parser.add_argument("--vad-min-span-ms", type=int, default=300)
    parser.add_argument("--vad-min-total-ms", type=int, default=300)
    parser.add_argument("--vad-padding-ms", type=int, default=250)
    parser.add_argument("--defer-during-drain", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--hybrid-during-drain", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--once", action="store_true", help="Drain currently ready jobs and exit")
    args = parser.parse_args()
    if args.cpu_threads < 1 or any(not 0 <= value < float("inf") for value in (args.settle_seconds, args.queue_grace_seconds)):
        parser.error("Use positive CPU threads and finite, nonnegative queue intervals")
    if not (1 <= args.vad_min_span_ms <= 10000 and 1 <= args.vad_min_total_ms <= 60000 and
            0 <= args.vad_padding_ms <= 2000):
        parser.error("Invalid speech filter duration or padding")
    vad = dict(minimum_ms=args.vad_min_span_ms, total_ms=args.vad_min_total_ms, pad_ms=args.vad_padding_ms)
    try:
        rules = load_rules(args.moment_rules)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"Invalid moment rules: {exc}")
    logging.basicConfig(level=logging.INFO)
    lower_worker_priority()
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
        hybrid = load_preview_model(args.model_dir) if model and args.defer_during_drain and args.hybrid_during_drain else None
        while True:
            try:
                if work_once(store, args.settle_seconds, model, labeler, queue_grace=args.queue_grace_seconds, rules=rules, vad=vad, defer_during_drain=args.defer_during_drain, hybrid_model=hybrid):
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

