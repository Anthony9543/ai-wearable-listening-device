"""Local ONNX diarization and optional comparison to one enrolled speaker."""
from dataclasses import dataclass, replace
import hashlib
import json
import logging
import math
from pathlib import Path
import wave

import numpy as np
from speaker_passages import passage_matches, restore_passages
from storage import confirmed_speaker_rows, speaker_feedback_hash


ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "work" / "speaker-models"
VOICEPRINT = ROOT / "work" / "wearable-private" / "voiceprint-anthony.npy"
RATE = 16000
MIN_TURN = 1.0
VERIFY_WINDOW = 2.5
OTHER_MERGE_THRESHOLD = 0.65
OTHER_MIN_WINDOWS = 2
OTHER_WINDOW_LIMIT = 8
OTHER_OVERLAP_LIMIT = 0.25
DEFAULT_THRESHOLD = 0.55
DEFAULT_CLUSTER_THRESHOLD = 0.5
MIN_CONFIRMED_EXAMPLES = 5
SHORT_MATCH_MAX_BOOST = 0.10
MAX_FEEDBACK_PER_RECORDING = 3
FEEDBACK_GUARD = 0.05
NEGATIVE_MARGIN = 0.08


def read_audio(path):
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("Expected 16 kHz mono 16-bit PCM WAV")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768


def unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(vector)
    if vector.ndim != 1 or not np.isfinite(norm) or norm == 0:
        raise ValueError("Invalid speaker embedding")
    return vector / norm


def cosine(a, b):
    return float(np.clip(np.dot(a, b), -1, 1))


class Embedder:
    def __init__(self, model_dir, threads=2):
        import sherpa_onnx as sherpa

        path = model_dir / "embedding.onnx"
        if not path.is_file():
            raise ValueError("Missing local embedding.onnx")
        self.config = sherpa.SpeakerEmbeddingExtractorConfig(
            model=str(path.resolve()), provider="cpu", num_threads=threads
        )
        if not self.config.validate():
            raise ValueError("Invalid local speaker embedding configuration")
        self.model = sherpa.SpeakerEmbeddingExtractor(self.config)

    def embedding(self, audio):
        stream = self.model.create_stream()
        stream.accept_waveform(RATE, np.ascontiguousarray(audio, dtype=np.float32))
        stream.input_finished()
        if not self.model.is_ready(stream):
            raise ValueError("Speaker sample is too short")
        return unit(self.model.compute(stream))

    def load_voiceprint(self, path):
        vector = np.load(path, allow_pickle=False)
        if not isinstance(vector, np.ndarray) or vector.shape != (self.model.dim,):
            raise ValueError("Voiceprint is incompatible with the configured embedding model")
        return unit(vector)


def short_profile_path(voiceprint):
    return voiceprint.with_name(voiceprint.stem + "-short.npz")


def fingerprint_file(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


@dataclass
class Turn:
    start_s: float
    end_s: float
    cluster: int
    speaker: str = "Unknown"
    speaker_score: float | None = None


class SpeakerLabeler:
    def __init__(self, model_dir, voiceprint, threshold=DEFAULT_THRESHOLD, threads=2,
                 cluster_threshold=DEFAULT_CLUSTER_THRESHOLD):
        import sherpa_onnx as sherpa

        if not 0 <= threshold <= 1:
            raise ValueError("Speaker threshold must be between 0 and 1")
        if not 0 < cluster_threshold <= 2:
            raise ValueError("Speaker clustering threshold must be greater than 0 and at most 2")
        path = model_dir / "segmentation.onnx"
        if not path.is_file() or not voiceprint.is_file():
            raise ValueError("Local segmentation.onnx and an enrolled voiceprint are required")
        self.embedder = Embedder(model_dir, threads)
        self.reference = self.embedder.load_voiceprint(voiceprint)
        self.threshold = threshold
        self.cluster_threshold = cluster_threshold
        self.short_reference = None
        self.feedback_reference = None
        self.negative_reference = None
        self.feedback_hash = None
        self.adapt_confirmed_speaker = False
        self.feedback_cache = {}
        short_profile = short_profile_path(voiceprint)
        if short_profile.is_file():
            with np.load(short_profile, allow_pickle=False) as profile:
                if "confirmed_examples" not in profile:
                    logging.getLogger(__name__).warning("Ignoring short-turn speaker profile without confirmed_examples")
                elif profile["confirmed_examples"].item() < MIN_CONFIRMED_EXAMPLES:
                    logging.getLogger(__name__).warning("Ignoring short-turn speaker profile with fewer than %d confirmed examples",
                                                        MIN_CONFIRMED_EXAMPLES)
                elif (profile["enrollment"].item() == fingerprint_file(voiceprint) and
                      profile["model"].item() == fingerprint_file(model_dir / "embedding.onnx")):
                    self.short_reference = unit(profile["vector"])
                    if self.short_reference.shape != self.reference.shape:
                        raise ValueError("Short-turn voice profile is incompatible with enrollment")
        config = sherpa.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(path.resolve()), window_shift_ratio=0.2
                ),
                provider="cpu", num_threads=threads,
            ),
            embedding=self.embedder.config,
            clustering=sherpa.FastClusteringConfig(num_clusters=-1, threshold=cluster_threshold),
            min_duration_on=0.25,
            min_duration_off=0.3,
        )
        if not config.validate():
            raise ValueError("Invalid local diarization configuration")
        self.diarizer = sherpa.OfflineSpeakerDiarization(config)

    def use_confirmed_feedback(self, store, device, current_recording):
        self.feedback_reference = self.negative_reference = None
        with store.connect() as db:
            rows = confirmed_speaker_rows(db, device, current_recording)
        self.feedback_hash = speaker_feedback_hash(rows)
        references = {False: [], True: []}
        next_cache = {}
        for recording, artifact, payload in rows:
            marks = json.loads(payload)
            for negative, kinds in enumerate(("anthony_passages", "not_anthony_passages")):
                passages = marks.get(kinds, ())
                other = marks.get("anthony_passages" if negative else "not_anthony_passages", ())
                # Old or hand-edited conflicting rows are deliberately excluded from both references.
                passages = [p for p in passages if not any(
                    p["start_s"] < q["end_s"] and p["end_s"] > q["start_s"] for q in other)]
                if not passages:
                    continue
                key = (device, recording, artifact, hashlib.sha256(payload.encode()).digest(), negative)
                try:
                    samples = self.feedback_cache.get(key)
                    if samples is None:
                        samples = self.feedback_embeddings(store.root, artifact, passages, negative=bool(negative))
                except (OSError, ValueError, KeyError, TypeError, wave.Error):
                    continue
                next_cache[key] = samples
                references[bool(negative)].extend((recording, sample) for sample in samples)
        self.feedback_cache = next_cache
        self.feedback_reference = self.coherent_reference(references[False])
        self.negative_reference = self.coherent_reference(references[True])

    @staticmethod
    def coherent_reference(vectors):
        if len(vectors) >= MIN_CONFIRMED_EXAMPLES:
            center = unit(np.mean([vector for _, vector in vectors], axis=0))
            inliers = [(recording, vector) for recording, vector in vectors if cosine(vector, center) >= 0.8]
            if len(inliers) >= MIN_CONFIRMED_EXAMPLES and len({recording for recording, _ in inliers}) >= 2:
                return unit(np.mean([vector for _, vector in inliers], axis=0))
        return None

    def negative_veto(self, embedding):
        negative = getattr(self, "negative_reference", None)
        if negative is None:
            return False
        positive = cosine(embedding, self.reference)
        learned = getattr(self, "feedback_reference", None)
        if learned is not None:
            positive = max(positive, cosine(embedding, learned))
        return cosine(embedding, negative) > positive + NEGATIVE_MARGIN

    def feedback_embeddings(self, root, artifact, passages, *, negative=False):
        folder = root / "processed"
        path = (root / artifact).resolve()
        if not path.is_relative_to(folder):
            return []
        result = json.loads(path.read_text(encoding="utf-8"))
        wav = (path.parent / result["wav_file"]).resolve()
        if wav.parent != path.parent or wav.suffix.lower() != ".wav":
            return []
        verified = []
        spans = restore_passages(result["utterances"], passages)
        with wave.open(str(wav), "rb") as stream:
            if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (RATE, 1, 2):
                return []
            for start, end, text in sorted({(p["start_s"], p["end_s"], p["text"]) for p in passages}):
                mark = {"start_s": start, "end_s": end, "text": text}
                matches = {(span["start_s"], span["end_s"]) for span in spans if passage_matches(span, mark)}
                if len(matches) != 1:
                    continue
                start, end = next(iter(matches))
                if end - start < 1.0:
                    continue
                if len({turn["cluster"] for turn in result.get("speaker_turns", ())
                        if turn["start_s"] < end and turn["end_s"] > start}) != 1:
                    continue
                first, final = round(start * RATE), round(end * RATE)
                if final > stream.getnframes() or first < 0 or any(
                    start < right and end > left for left, right, _ in verified
                ):
                    continue
                frames = final - first
                max_window = 5 * RATE // 2
                windows = max((frames + max_window - 1) // max_window, round(frames / (2 * RATE)))
                for i in range(windows):
                    left = first + i * frames // windows
                    right = first + (i + 1) * frames // windows
                    stream.setpos(left)
                    audio = np.frombuffer(stream.readframes(right - left),
                                          dtype="<i2").astype(np.float32) / 32768
                    try:
                        vector = self.embedder.embedding(audio)
                    except ValueError:
                        continue
                    if negative or cosine(vector, self.reference) >= self.threshold - FEEDBACK_GUARD:
                        verified.append((left / RATE, right / RATE, vector))
                    if len(verified) >= MAX_FEEDBACK_PER_RECORDING:
                        break
                if len(verified) >= MAX_FEEDBACK_PER_RECORDING:
                    break
        return [vector for _, _, vector in verified]

    def turns(self, audio):
        if len(audio) < RATE / 4:
            return []
        duration = len(audio) / RATE
        # The segmentation model needs an analysis window even for a short clip.
        padded = np.pad(audio, (0, max(0, 10 * RATE - len(audio))))
        result = self.diarizer.process(padded).sort_by_start_time()
        turns = [Turn(max(0, t.start), min(duration, t.end), t.speaker)
                 for t in result if min(duration, t.end) > max(0, t.start)]
        return self.label_turns(audio, turns)

    def label_turns(self, audio, turns):
        """Verify short windows even when a long mixed turn scores below threshold."""
        labeled = []
        evidence = {}
        for turn, peers in overlapping(turns, turns):
            start, end = turn.start_s, turn.end_s
            count = max(1, math.ceil((end - start) / VERIFY_WINDOW))
            for index in range(count):
                part = replace(turn, start_s=start + (end - start) * index / count,
                               end_s=start + (end - start) * (index + 1) / count, speaker="Unknown")
                embedding = self.turn_embedding(audio, part, peers)
                part.speaker_score = self.score_embedding(embedding) if embedding is not None else None
                if part.speaker_score is not None:
                    part.speaker = "Anthony" if part.speaker_score >= self.threshold else "Other"
                    if part.speaker == "Other":
                        evidence.setdefault(part.cluster, []).append(embedding)
                labeled.append(part)
        return merge_other_turns(labeled, evidence)

    def score_turn(self, audio, turn, peers):
        embedding = self.turn_embedding(audio, turn, peers)
        return self.score_embedding(embedding) if embedding is not None else None

    def turn_embedding(self, audio, turn, peers):
        # Score only the longest continuous stretch clear of another speaker.
        start = turn.start_s
        clean = []
        for peer in peers:
            if (peer.cluster == turn.cluster or peer.end_s <= turn.start_s or
                    peer.start_s >= turn.end_s):
                continue
            if peer.start_s > start:
                clean.append((start, peer.start_s))
            start = max(start, peer.end_s)
        clean.append((start, turn.end_s))
        start, end = max(clean, key=lambda part: part[1] - part[0])
        if end - start < MIN_TURN:
            return None
        center = (start + end) / 2
        left = max(start, center - 4)
        right = min(end, center + 4)
        try:
            return self.embedder.embedding(audio[round(left * RATE):round(right * RATE)])
        except ValueError:
            return None

    def score_embedding(self, embedding):
        primary = cosine(embedding, self.reference)
        return min(primary, self.threshold - 1e-6) if self.negative_veto(embedding) else primary

    def score_short(self, embedding):
        primary = cosine(embedding, self.reference)
        if self.short_reference is None:
            return primary
        nearby = cosine(embedding, self.short_reference)
        return max(primary, min(nearby, primary + SHORT_MATCH_MAX_BOOST))

    def refine_passages(self, audio, passages, turns):
        if self.short_reference is None and self.feedback_reference is None:
            return
        mixed_clusters = {turn.cluster for turn in turns if turn.speaker == "Anthony"}
        for passage, candidates in overlapping(passages, turns):
            start, end = passage["start_s"], passage["end_s"]
            if passage["speaker"] == "Anthony" or not MIN_TURN <= end - start <= 2.5:
                continue
            clusters = {turn.cluster for turn in candidates}
            if len(clusters) > 1 or (passage["speaker"] != "Unknown" and not clusters & mixed_clusters):
                continue
            can_learn = (self.feedback_reference is not None and passage["speaker"] == "Unknown"
                         and not any(turn.speaker.startswith("Other") for turn in candidates))
            if self.short_reference is None and not can_learn:
                continue
            try:
                embedding = self.embedder.embedding(audio[round(start * RATE):round(end * RATE)])
            except ValueError:
                continue
            score = self.score_short(embedding)
            source = "short_match"
            if can_learn:
                primary = cosine(embedding, self.reference)
                learned = min(cosine(embedding, self.feedback_reference), primary + SHORT_MATCH_MAX_BOOST)
                if learned > score:
                    score, source = learned, "confirmed_feedback"
            if score >= self.threshold and not self.negative_veto(embedding):
                passage.update(speaker="Anthony", speaker_score=score, speaker_source=source)
                for word in passage["words"]:
                    word.update(speaker="Anthony", speaker_score=score, speaker_source=source)


def merge_other_turns(turns, evidence):
    """Merge only supported, non-overlapping other-voice profiles."""
    owners = {turn.cluster for turn in turns if turn.speaker == "Anthony"}
    clusters = {}
    for turn in turns:
        clusters.setdefault(turn.cluster, []).append(turn)
    profiles = {}
    for cluster, windows in evidence.items():
        if cluster in owners or len(windows) < OTHER_MIN_WINDOWS:
            continue
        # Spread evidence over the cluster instead of favoring its opening.
        indices = np.linspace(0, len(windows) - 1, min(len(windows), OTHER_WINDOW_LIMIT), dtype=int)
        try:
            profiles[cluster] = unit(np.mean([windows[index] for index in indices], axis=0))
        except ValueError:
            continue

    def overlap(left, right):
        return any(min(a.end_s, b.end_s) - max(a.start_s, b.start_s) >= OTHER_OVERLAP_LIMIT
                   for a, peers in overlapping(clusters[left], clusters[right]) for b in peers)

    families = []
    for cluster in clusters:
        match = None
        if cluster in profiles:
            for family in families:
                if all(peer in profiles and cosine(profiles[cluster], profiles[peer]) >= OTHER_MERGE_THRESHOLD
                       and not overlap(cluster, peer) for peer in family):
                    match = family
                    break
        if match is None:
            families.append([cluster])
        else:
            match.append(cluster)
    representative = {cluster: family[0] for family in families for cluster in family}
    labels = {}
    turns = sorted(turns, key=lambda item: item.start_s)
    for turn in turns:
        turn.cluster = representative[turn.cluster]
        if turn.speaker == "Other":
            turn.speaker = labels.setdefault(turn.cluster, f"Other {len(labels) + 1}")
    return turns


def overlapping(items, turns):
    """Sweep overlapping turns against chronological items."""
    active = []
    index = 0
    for item in items:
        start, end = (item.start_s, item.end_s) if isinstance(item, Turn) else (item["start_s"], item["end_s"])
        while index < len(turns) and turns[index].start_s < end:
            active.append(turns[index])
            index += 1
        active = [turn for turn in active if turn.end_s > start]
        yield item, [turn for turn in active if turn.start_s < end]


def label_words(utterances, turns):
    """Align timestamped words and split text whenever its speaker changes."""
    passages = []
    word_groups = [u.get("words") or [{k: u[k] for k in ("start_s", "end_s", "text")}]
                   for u in utterances]
    words = sorted((w for group in word_groups for w in group), key=lambda w: w["start_s"])
    candidates_by_word = {id(w): candidates for w, candidates in overlapping(words, turns)}
    for words in word_groups:
        groups = []
        for word in words:
            best = sorted(((min(word["end_s"], t.end_s) - max(word["start_s"], t.start_s), t)
                           for t in candidates_by_word[id(word)]), key=lambda pair: pair[0], reverse=True)
            turn = best[0][1] if best else None
            if best and any(t.cluster != turn.cluster and n >= best[0][0] * 0.8 for n, t in best[1:]):
                turn = None
            speaker = turn.speaker if turn else "Unknown"
            score = turn.speaker_score if turn else None
            word.update(speaker=speaker, speaker_score=score)
            if not groups or groups[-1]["speaker"] != speaker:
                groups.append({"start_s": word["start_s"], "end_s": word["end_s"], "speaker": speaker, "words": []})
            groups[-1]["words"].append(word)
            groups[-1]["end_s"] = word["end_s"]
        for group in groups:
            group["text"] = "".join(word["text"] for word in group["words"]).strip()
            scores = [word["speaker_score"] for word in group["words"] if word["speaker_score"] is not None]
            group["speaker_score"] = sum(scores) / len(scores) if scores else None
            passages.append(group)
    return passages
