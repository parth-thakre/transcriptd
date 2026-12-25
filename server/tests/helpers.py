"""Fakes and audio shared by the tests (fixtures are in conftest.py)."""

import io

import numpy as np
import soundfile as sf

from transcriptd.asr.base import Transcript, Word


class FakeEngine:
    name = "fake"
    model_name = "fake"

    def __init__(self, words, scored=True):
        self._words, self._scored = words, scored

    def transcribe(self, req):
        return Transcript(words=list(self._words), language="en", scored=self._scored, engine="fake", model="fake")

    def close(self):
        pass


def words(text, conf=0.9):
    return [Word(t, i * 100, i * 100 + 90, conf) for i, t in enumerate(text.split())]


def finish(p, text, **kw):
    """`text` as an unscored transcript, through everything after ASR."""
    t = Transcript(words=words(text, conf=1.0), language="en", scored=False, engine="fake", model="fake")
    return p.finish(t, profile=p.settings.default_profile, duration_ms=1000, **kw)


def wav_bytes(pcm=1.0):
    """A 16 kHz PCM16 WAV of `pcm` (samples, or that many seconds of silence)."""
    buf = io.BytesIO()
    sf.write(buf, pcm if isinstance(pcm, np.ndarray) else np.zeros(int(16000 * pcm), dtype=np.float32), 16000,
             format="WAV", subtype="PCM_16")
    return buf.getvalue()


def save_take(client) -> int:
    """Upload a take, saved; its dictation id."""
    r = client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}, data={"save": "true"})
    return r.json()["dictation_id"]
