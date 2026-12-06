"""Offline per-segment speech detection and timestamp-preserving transcription."""
from importlib.metadata import version
import json
import logging

from protocol import RATE

LOG = logging.getLogger(__name__)
ENGINE = "silero"


def silero(audio, threshold, minimum_ms):
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    return get_speech_timestamps(audio, VadOptions(
        threshold=threshold, min_speech_duration_ms=minimum_ms,
        min_silence_duration_ms=200, speech_pad_ms=0,
    ))


def detect(audio, sensitivity=50, minimum_ms=300, total_ms=300, detector=silero):
    threshold = 0.75 - 0.005 * sensitivity
    try:
        spans = [[max(0, s["start"] * 1000 // RATE),
                  min(len(audio), s["end"]) * 1000 // RATE] for s in detector(audio, threshold, minimum_ms)]
        spans = [s for s in spans if s[1] - s[0] >= minimum_ms]
        duration = sum(end - start for start, end in spans)
        if duration < total_ms:
            spans, duration = [], 0
        return ("speech" if spans else "no_speech"), spans, duration
    except Exception as exc:
        LOG.warning("Offline VAD failed (%s); transcribing the whole segment", type(exc).__name__)
        return "error", [], None


def padded(spans, limit, pad_ms):
    merged = []
    pad = pad_ms * RATE // 1000
    for start, end in spans:
        start = max(0, start * RATE // 1000 - pad)
        end = min(limit, end * RATE // 1000 + pad)
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def analyze(model, pcm, sensitivity, *, minimum_ms=300, total_ms=300, pad_ms=250):
    import numpy as np

    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    decision, spans, speech_ms = detect(audio, sensitivity, minimum_ms, total_ms)
    windows = [(0, len(audio))] if decision == "error" else padded(spans, len(audio), pad_ms)
    utterances, language = [], None
    for begin, end in windows:
        output, info = model.transcribe(audio[begin:end], beam_size=1, vad_filter=False, word_timestamps=True)
        language = language or info.language
        offset = begin / RATE
        limit = end / RATE
        for span in output:
            utterances.append({
                "start_s": min(limit, offset + span.start),
                "end_s": min(limit, offset + span.end), "text": span.text.strip(),
                "words": [{"start_s": min(limit, offset + w.start), "end_s": min(limit, offset + w.end),
                           "text": w.word} for w in span.words or []],
            })
    return (None if speech_ms is None else speech_ms / 1000,
            None if speech_ms is None else speech_ms * RATE / (1000 * len(audio)),
            json.dumps(spans), ENGINE, version("faster-whisper"), decision, json.dumps(utterances), language)


def assemble(segments, analyses):
    offset = 0.0
    language = None
    utterances, gaps = [], []
    for segment, row in zip(segments, analyses, strict=True):
        duration = segment["pcm_bytes"] / (2 * RATE)
        language = language or row["language"]
        for span in json.loads(row["utterances"]):
            for timed in [span, *span["words"]]:
                timed["start_s"] += offset
                timed["end_s"] += offset
            utterances.append(span)
        if row["vad_decision"] != "error":
            cursor = 0.0
            for lower, upper in [*json.loads(row["speech_spans"]), (duration * 1000, duration * 1000)]:
                if lower / 1000 > cursor:
                    start, end = offset + cursor, offset + lower / 1000
                    if gaps and abs(gaps[-1][1] - start) < 0.001:
                        gaps[-1][1] = end
                    else:
                        gaps.append([start, end])
                cursor = upper / 1000
        offset += duration
    return {"engine": "faster-whisper", "language": language,
            "utterances": utterances,
            "no_speech": bool(analyses) and all(row["vad_decision"] == "no_speech" for row in analyses),
            "speech_gaps": [g for g in gaps if g[1] - g[0] >= 3]}
