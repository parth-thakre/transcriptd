"""Engine-neutral transcript types and the engine interface.

Every engine returns a Transcript made of Words with timestamps and a confidence in
[0, 1] (NaN-free; engines that cannot score a word return 1.0 and set `scored=False`
on the transcript so downstream code knows not to trust the numbers).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import numpy as np


@dataclass(slots=True)
class Word:
    text: str
    start_ms: int
    end_ms: int
    conf: float = 1.0

    def to_dict(self) -> dict:
        return {"text": self.text, "start_ms": self.start_ms, "end_ms": self.end_ms, "conf": round(self.conf, 3)}


def spread(parts: list[str], start_ms: float, span_ms: float) -> list[Word]:
    """Words with no times of their own, spread evenly over the span they were said in."""
    step = span_ms / max(len(parts), 1)
    return [Word(p, int(start_ms + i * step), int(start_ms + (i + 1) * step)) for i, p in enumerate(parts)]


@dataclass(slots=True)
class Transcript:
    words: list[Word]
    language: str | None = None
    scored: bool = True  # False when conf values are placeholders
    engine: str = ""
    model: str = ""
    timings_ms: dict[str, float] = field(default_factory=dict)
    members: dict[str, str] = field(default_factory=dict)  # ensemble: each member profile's raw text

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words).strip()


@dataclass(slots=True)
class TranscribeRequest:
    pcm: np.ndarray  # float32 mono 16 kHz
    language: str | None = None  # None = auto/detect where the engine supports it
    prompt_terms: list[str] = field(default_factory=list)  # vocab terms for biasing


class Engine(Protocol):
    name: str
    model_name: str

    def transcribe(self, req: TranscribeRequest) -> Transcript: ...

    def close(self) -> None: ...
