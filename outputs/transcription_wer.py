"""Measure word error rate for a local transcript or a local faster-whisper run."""
import argparse
import json
from pathlib import Path
import re
import unicodedata


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", text)


def score(reference, hypothesis):
    if not reference:
        raise ValueError("The reference must contain at least one word")
    # Each cell stores cumulative cost, substitutions, deletions, insertions.
    previous = [(i, 0, 0, i) for i in range(len(hypothesis) + 1)]
    for i, expected in enumerate(reference, 1):
        row = [(i, 0, i, 0)]
        for j, actual in enumerate(hypothesis, 1):
            if actual == expected:
                row.append(previous[j - 1])
            else:
                substitute = previous[j - 1]
                delete = previous[j]
                insert = row[j - 1]
                row.append(min(
                    (substitute[0] + 1, substitute[1] + 1, substitute[2], substitute[3]),
                    (delete[0] + 1, delete[1], delete[2] + 1, delete[3]),
                    (insert[0] + 1, insert[1], insert[2], insert[3] + 1),
                    key=lambda cell: cell[0],
                ))
        previous = row
    errors, substitutions, deletions, insertions = previous[-1]
    hits = len(reference) - substitutions - deletions
    return {"wer": errors / len(reference), "reference_words": len(reference), "hypothesis_words": len(hypothesis),
            "substitutions": substitutions, "deletions": deletions, "insertions": insertions, "hits": hits}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path, help="Plain-text reference transcript")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--hypothesis", type=Path, help="Plain-text transcript from another run")
    source.add_argument("--wav", type=Path, help="Local WAV to run through faster-whisper")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--language")
    args = parser.parse_args()
    try:
        reference = words(args.reference.read_text(encoding="utf-8-sig"))
        if args.wav:
            if not args.model_dir:
                parser.error("--wav requires a local --model-dir")
            from worker import load_model

            model = load_model(args.model_dir, 2, args.device)
            spans, _ = model.transcribe(str(args.wav), beam_size=1, vad_filter=True, language=args.language)
            hypothesis = words(" ".join(span.text for span in spans))
        else:
            hypothesis = words(args.hypothesis.read_text(encoding="utf-8-sig"))
        report = score(reference, hypothesis)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
