"""Score local speaker labeling against hand-labeled time intervals."""
import argparse
import json
from pathlib import Path
import time

from speaker_labels import DEFAULT_THRESHOLD, MODEL_DIR, VOICEPRINT, RATE, SpeakerLabeler, read_audio


def evaluate(turns, expected, duration):
    if not isinstance(expected, list) or not expected:
        raise ValueError("Reference must be a nonempty array of labeled intervals")
    refs = sorted((float(r["start_s"]), float(r["end_s"]), r["speaker"]) for r in expected)
    for index, (start, end, label) in enumerate(refs):
        if (not 0 <= start < end <= duration or label not in {"Anthony", "Other"} or
                (index and refs[index - 1][1] > start)):
            raise ValueError("Reference intervals must be in bounds, nonoverlapping and labeled Anthony or Other")
    counts = {"Anthony": 0.0, "Other": 0.0}
    correct = unknown = false_accept = false_reject = 0.0
    for start, end, label in refs:
        counts[label] += end - start
        relevant = [t for t in turns if t.start_s < end and t.end_s > start]
        cuts = {start, end}
        cuts.update(max(start, t.start_s) for t in relevant)
        cuts.update(min(end, t.end_s) for t in relevant)
        cuts = sorted(cuts)
        for left, right in zip(cuts, cuts[1:]):
            labels = {t.speaker for t in relevant if t.start_s < right and t.end_s > left}
            result = labels.pop() if len(labels) == 1 else "Unknown"
            result = "Other" if result.startswith("Other ") else result
            seconds = right - left
            correct += seconds if result == label else 0
            unknown += seconds if result == "Unknown" else 0
            false_accept += seconds if result == "Anthony" and label == "Other" else 0
            false_reject += seconds if result == "Other" and label == "Anthony" else 0
    total = sum(counts.values())
    return {"labeled_seconds": total, "anthony_seconds": counts["Anthony"], "other_seconds": counts["Other"],
            "accuracy": correct / total, "coverage": 1 - unknown / total, "unknown_seconds": unknown,
            "false_accept_seconds": false_accept, "false_reject_seconds": false_reject,
            "false_accept_rate": false_accept / counts["Other"] if counts["Other"] else None,
            "false_reject_rate": false_reject / counts["Anthony"] if counts["Anthony"] else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    parser.add_argument("reference", type=Path, help="JSON [{start_s,end_s,speaker}, ...]")
    parser.add_argument("--speaker-model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--voiceprint", type=Path, default=VOICEPRINT)
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument("--cluster-threshold", type=float, default=0.5)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    try:
        labeler = SpeakerLabeler(args.speaker_model_dir, args.voiceprint, args.threshold, args.threads,
                                cluster_threshold=args.cluster_threshold)
        audio = read_audio(args.wav)
        reference = json.loads(args.reference.read_text(encoding="utf-8-sig"))
        started = time.perf_counter()
        turns = labeler.turns(audio)
        elapsed = time.perf_counter() - started
        duration = len(audio) / RATE
        report = evaluate(turns, reference, duration)
    except (ImportError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))
    report.update(threshold=args.threshold, cluster_threshold=args.cluster_threshold,
                  cpu_threads=args.threads, elapsed_seconds=elapsed,
                  seconds_per_audio_minute=elapsed * 60 / duration, turns=len(turns))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
