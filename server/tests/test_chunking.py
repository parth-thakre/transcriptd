"""Long takes (asr/chunking.py): synthetic audio, fake engines, fake or real Silero VAD."""

from itertools import pairwise
from pathlib import Path

import numpy as np
import soundfile as sf

from transcriptd.asr.base import Transcript, Word
from transcriptd.asr.chunking import plan_chunks

SR = 16000
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _take(seconds: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    return (rng.standard_normal(int(seconds * SR)) * 0.01).astype(np.float32)


class WindowedEngine:
    name = "fake"
    model_name = "fake"

    def __init__(self, window_ms=30_000, long_form=True):
        self.window_ms, self.long_form, self.calls = window_ms, long_form, []

    def transcribe(self, req):
        ms = int(len(req.pcm) * 1000 / SR)
        self.calls.append(ms)
        words = [Word("speech", 0, 400), Word("ends", max(0, ms - 600), max(0, ms - 200))]
        if self.window_ms and ms > self.window_ms:
            words += [Word("Thanks", 30_000, 40_000), Word("for", 40_000, 50_000), Word("watching!", 50_000, 60_000)]
        return Transcript(words=words, language="en", scored=False, engine="fake", model="fake")

    def close(self):
        pass


def _setup(pipeline, engine, spans):
    p, reg, _ = pipeline
    reg._engines[reg.settings.default_profile] = engine
    seen = []
    p.speech_spans = lambda pcm: seen.append(len(pcm)) or spans
    return p, seen


def test_silent_tail_past_the_window_is_dropped(pipeline):
    eng = WindowedEngine()
    p, seen = _setup(pipeline, eng, [(300, 13_500), (14_200, 26_600)])
    r = p.process(_take(30.26))
    assert seen and eng.calls == [27_100] and "Thanks" not in r.raw_text


def test_engine_without_long_form_gets_pieces_cut_at_pauses(pipeline):
    eng = WindowedEngine(long_form=False)
    spans = [(0, 9_000), (9_600, 18_300), (19_100, 27_400), (27_700, 36_600), (37_000, 46_000), (47_000, 55_000)]
    p, _ = _setup(pipeline, eng, spans)
    r = p.process(_take(55.2))
    assert len(eng.calls) == 2 and all(ms <= 29_500 for ms in eng.calls) and "Thanks" not in r.raw_text
    starts = [w.start_ms for w in r.words]
    cut = eng.calls[0]
    assert starts == sorted(starts) and r.words[2].start_ms == cut
    assert any(a_end < cut < b_start for (_, a_end), (b_start, _) in pairwise(spans))


def test_short_take_unwindowed_engine_and_empty_vad_keep_take_whole(pipeline):
    eng = WindowedEngine()
    p, seen = _setup(pipeline, eng, [(0, 1000)])
    p.process(_take(29.9))
    assert seen == [] and eng.calls == [29_900]
    eng2 = WindowedEngine(window_ms=None)
    p, seen = _setup(pipeline, eng2, [(0, 1000)])
    p.process(_take(60.0))
    assert seen == [] and eng2.calls == [60_000]
    eng3 = WindowedEngine(long_form=False)
    p, _ = _setup(pipeline, eng3, [])
    p.process(_take(31.0))
    assert eng3.calls == [31_000]


def test_plan_chunks():
    spans = [(0, 9_000), (9_600, 18_300), (19_100, 27_400), (27_700, 36_600), (37_000, 46_000), (47_000, 55_000)]
    assert plan_chunks(spans, 56_000, 29_500) == [(0, 27_550), (27_550, 55_500)]
    assert plan_chunks(spans, 56_000, None) == [(0, 55_500)]
    assert plan_chunks([(0, 50_000)], 50_000, 29_500, edge_pad_ms=0) == [(0, 25_000), (25_000, 50_000)]
    assert plan_chunks([], 31_000, 29_500) == [(0, 31_000)]


def test_real_vad_drops_the_silent_tail_of_long_speech(pipeline):
    """Silero on public speech (JFK clip, 11 s) padded to 33 s with quiet noise."""
    from transcriptd.asr.chunking import SpeechSpans

    speech, rate = sf.read(FIXTURES / "jfk.wav", dtype="float32")
    assert rate == SR
    take = np.concatenate([speech, _take(33.0 - len(speech) / SR) * 0.1])
    eng = WindowedEngine()
    p, reg, _ = pipeline
    reg._engines[reg.settings.default_profile] = eng
    p.speech_spans = SpeechSpans(FIXTURES.parents[1] / "models")
    r = p.process(take)
    assert len(eng.calls) == 1 and 10_000 < eng.calls[0] < 13_000, eng.calls
    assert "Thanks" not in r.raw_text
