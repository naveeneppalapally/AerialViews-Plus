from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Any

POLICY = "sustained-exceptional-180-v1"
MIN_DURATION_MS = 180_000
THEMES = {"OCEAN_BEACH", "SNOW_MOUNTAINS", "FOREST", "NATURE", "CITIES", "SPACE", "ANIMALS", "DRONE", "WEATHER", "OTHER"}


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


@dataclass(frozen=True, order=True)
class Interval:
    start_ms: int
    end_ms: int

    def __post_init__(self):
        if type(self.start_ms) is not int or type(self.end_ms) is not int:
            raise ValueError("Bounds must be integer source milliseconds")
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError("Invalid half-open source interval")

    @property
    def duration_ms(self):
        return self.end_ms - self.start_ms

    def contains(self, other):
        return self.start_ms <= other.start_ms and other.end_ms <= self.end_ms

    def overlaps(self, other):
        return self.start_ms < other.end_ms and other.start_ms < self.end_ms


@dataclass(frozen=True)
class Source:
    source_id: str
    revision: str
    duration_ms: int
    creator_id: str
    creator_name: str
    provenance: str
    delivery: dict
    lineage: list[dict] = field(default_factory=list)
    title: str = ""
    width: int = 0
    height: int = 0
    external_id: str = ""
    origin_url: str = ""

    def __post_init__(self):
        if not all((self.source_id, self.revision, self.creator_id, self.creator_name, self.provenance)):
            raise ValueError("Source identity, revision and actual creator provenance are required")
        if type(self.duration_ms) is not int or self.duration_ms <= 0:
            raise ValueError("Unknown source duration remains pending metadata")


@dataclass(frozen=True)
class Candidate:
    source_id: str
    source_revision: str
    bounds: Interval
    footage_id: str
    footage_bounds: Interval
    candidate_id: str = ""
    policy: str = POLICY
    fixture: bool = False

    def __post_init__(self):
        if type(self.fixture) is not bool:
            raise ValueError('Explicit fixture provenance required')
        if not self.footage_id or self.bounds.duration_ms != self.footage_bounds.duration_ms:
            raise ValueError("Canonical footage mapping must be explicit and preserve duration")
        ident = "seg_" + digest({"source": self.source_id, "revision": self.source_revision,
                                 "bounds": asdict(self.bounds), "policy": self.policy})[:32]
        if self.candidate_id and self.candidate_id != ident:
            raise ValueError("Candidate identity disagrees with pipeline-owned bounds")
        object.__setattr__(self, "candidate_id", ident)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        return cls(**{**value, "bounds": Interval(**value["bounds"]),
                      "footage_bounds": Interval(**value["footage_bounds"])})


@dataclass(frozen=True)
class AuditRequest:
    candidate: Candidate
    bounds: Interval
    model: str
    model_revision: str
    prompt_sha256: str
    schema_sha256: str
    fps: float
    resolution: str
    processing: str
    audio: str
    generation: dict
    media_revision: str
    inspection_revision: str
    media_uri: str
    time_mapping: str = "ABSOLUTE_SOURCE_SECONDS"
    adapter_revision: str = "gemini-rest-static-2026-10-02-v1"

    def __post_init__(self):
        import math
        if not self.candidate.bounds.contains(self.bounds):
            raise ValueError("Audit subdivision is outside candidate")
        if not math.isfinite(self.fps) or self.fps <= 0:
            raise ValueError("Invalid sampling rate")
        if self.processing != "STATIC" or self.audio != "INCLUDED":
            raise ValueError("Acceptance requires static audiovisual inspection")
        if self.resolution not in {"LOW", "MEDIUM", "HIGH"}:
            raise ValueError("Invalid resolution")
        if self.time_mapping != "ABSOLUTE_SOURCE_SECONDS":
            raise ValueError("An independently verified source clock is required")
        if not all((self.model, self.model_revision, self.media_revision, self.inspection_revision,
                    self.prompt_sha256, self.schema_sha256, self.generation, self.media_uri, self.adapter_revision)):
            raise ValueError("Exact model, media, inspection and generation identity required")

    @property
    def key(self):
        return digest(asdict(self))


def subdivisions(bounds, max_duration_ms):
    if max_duration_ms <= 0:
        raise ValueError("Positive configured request size required")
    return [Interval(s, min(s + max_duration_ms, bounds.end_ms))
            for s in range(bounds.start_ms, bounds.end_ms, max_duration_ms)]


def union_ms(intervals):
    total, end = 0, -1
    for span in sorted(intervals):
        total += max(0, span.end_ms - max(span.start_ms, end))
        end = max(end, span.end_ms)
    return total
