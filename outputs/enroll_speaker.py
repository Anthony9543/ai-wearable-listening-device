"""Create the local Anthony voiceprint from Anthony-only XIAO WAVs."""
import argparse
import io
import itertools
from pathlib import Path

import numpy as np

from speaker_labels import Embedder, MODEL_DIR, RATE, VOICEPRINT, cosine, read_audio, unit
from storage import durable_write, file_lock


def enroll_audio(paths, embedder):
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    options = VadOptions(min_speech_duration_ms=250, min_silence_duration_ms=250, speech_pad_ms=0)
    clip_vectors = []
    weights = []
    windows = []
    durations = []
    for path in paths:
        audio = read_audio(path)
        spans = get_speech_timestamps(audio, options)
        speech = np.concatenate([audio[s["start"]:s["end"]] for s in spans]) if spans else np.empty(0)
        durations.append(len(speech) / RATE)
        if len(speech) < 2 * RATE:
            raise ValueError("Each enrollment clip needs at least two seconds of detected speech")
        chunks = np.array_split(speech, max(1, round(len(speech) / (5 * RATE))))
        vectors = [embedder.embedding(part) for part in chunks]
        clip_vectors.append(unit(np.average(vectors, axis=0, weights=[len(part) for part in chunks])))
        weights.append(len(speech))
        windows.extend(vectors)
    total = sum(durations)
    if total < 30:
        raise ValueError(f"Only {total:.1f} seconds of speech detected. At least 30 required, 60–120 recommended.")
    comparisons = [cosine(a, b) for a, b in itertools.combinations(clip_vectors, 2)]
    window_scores = [cosine(a, b) for a, b in zip(windows, windows[1:])]
    return unit(np.average(clip_vectors, axis=0, weights=weights)), durations, comparisons, window_scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wavs", nargs="+", type=Path, help="16 kHz mono WAVs containing only Anthony")
    parser.add_argument("--speaker-model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--replace", action="store_true", help="Explicitly replace the existing local enrollment")
    args = parser.parse_args()
    if not VOICEPRINT.parent.is_dir():
        parser.error("Create the wearable-private directory with restricted access before enrollment.")
    with file_lock(VOICEPRINT.with_suffix(".lock")):
        if VOICEPRINT.exists() and not args.replace:
            parser.error("Enrollment already exists. Use --replace to overwrite it.")
        try:
            vector, durations, comparisons, windows = enroll_audio(args.wavs, Embedder(args.speaker_model_dir))
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        data = io.BytesIO()
        np.save(data, vector, allow_pickle=False)
        durable_write(VOICEPRINT, data.getvalue())
    print(f"Detected speech: {sum(durations):.1f} s total across {len(durations)} clips.")
    print("Speech per clip (s): " + ", ".join(f"{seconds:.1f}" for seconds in durations))
    if comparisons:
        print(f"Across-clip cosine consistency: mean {np.mean(comparisons):.3f}, minimum {min(comparisons):.3f}.")
    else:
        print("Across-clip cosine consistency needs at least two clips.")
    print(f"Adjacent-window cosine consistency: mean {np.mean(windows):.3f}, minimum {min(windows):.3f}.")
    if not 60 <= sum(durations) <= 120:
        print("Recommended enrollment length is 60–120 seconds of detected speech.")
    print(f"Saved voiceprint: {VOICEPRINT}")


if __name__ == "__main__":
    main()
