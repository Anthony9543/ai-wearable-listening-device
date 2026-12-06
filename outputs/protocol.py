"""Wire constants and the HMAC calculation shared by the intake and test client."""
import hashlib
import hmac
from typing import Annotated, Literal
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
import json
import re

ENDPOINT = "/v1/segments"
RATE = 16_000
SAMPLE_BYTES = 2
FULL_BYTES = RATE * SAMPLE_BYTES * 300
MAX_METADATA = 65_536
MAX_BODY = FULL_BYTES + MAX_METADATA + 16_384
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
Offset = Annotated[int, Field(ge=0, le=2**63 - 1)]


class AudioFormat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sample_rate: int = Field(ge=1)
    bits: int = Field(ge=1)
    channels: int = Field(ge=1)


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: Identifier
    recording_id: Identifier
    segment_seq: Offset
    boot_id: Identifier
    boot_ms: Offset | None = None
    format: AudioFormat
    start_time: str | None
    time_confidence: Literal["synced", "uncertain"]
    monotonic_sample_offset: Offset
    bookmarks: list[Offset]
    sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    complete: bool
    codec: Literal["pcm_s16le", "ima_adpcm"] | None = None
    speech_score: Annotated[int, Field(ge=0, le=100)] | None = None
    recording_end_seq: Annotated[int, Field(ge=0, le=300)] | None = None
    settings_revision: Offset | None = None
    segment_seconds: Annotated[int, Field(ge=15, le=300)] | None = None
    dropped_samples: Offset | None = None
    battery_mv: Annotated[int, Field(ge=0, le=6000)] | None = None

    @model_validator(mode="after")
    def validate_time(self):
        if self.recording_end_seq is not None and (
            self.segment_seq > self.recording_end_seq or
            (not self.complete and self.segment_seq != self.recording_end_seq)
        ):
            raise ValueError("Chunk sequence or truncation disagrees with the recording seal")
        value = self.start_time
        if value is None and self.time_confidence == "uncertain":
            return self
        if not value or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value
        ):
            raise ValueError("start_time must be RFC 3339 with a timezone, or null when uncertain")
        datetime.fromisoformat(value)
        if not value.endswith("Z") and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
            raise ValueError("Invalid start_time timezone offset")
        return self


class Rejected(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate metadata property")
        result[key] = value
    return result


def parse_metadata(raw):
    try:
        return Metadata.model_validate(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object))
    except (ValidationError, ValueError, RecursionError) as exc:
        raise Rejected(422, "INVALID_METADATA", "The UTF-8 JSON sidecar does not match the metadata schema") from exc


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def signature(secret, metadata_bytes, pcm_digest):
    message = f"wearable-v1\nPOST\n{ENDPOINT}\n{sha256(metadata_bytes)}\n{pcm_digest}\n"
    return hmac.digest(secret, message.encode("ascii"), "sha256").hex()


def control_signature(secret, path, raw):
    message = f"wearable-control-v1\nPOST\n{path}\n{sha256(raw)}\n"
    return hmac.digest(secret, message.encode("ascii"), "sha256").hex()

