"""ROVER ensemble (asr/ensemble.py): fake engines, invented sentences."""

from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from transcriptd.asr.base import TranscribeRequest, Transcript, Word
from transcriptd.asr.ensemble import EnsembleEngine, spoken_keys
from transcriptd.asr.registry import EngineRegistry
from transcriptd.config import ProfileConfig, Settings


class Fake:
    name = "fake"

    def __init__(self, text, *, conf=1.0, scored=False, quality=0, fail=False, model="fake", window_ms=None):
        self.text, self.conf, self.scored, self.fail = text, conf, scored, fail
        self.caps = SimpleNamespace(max_timestamp_kind="word" if quality else None)
        self.model_name, self.window_ms = model, window_ms

    def transcribe(self, req):
        if self.fail:
            raise RuntimeError("model fell over")
        conf = self.conf if isinstance(self.conf, list) else [self.conf] * len(self.text.split())
        base = 1000 if self.caps.max_timestamp_kind else 0
        words = [Word(t, base + i * 300, base + i * 300 + 250, c) for i, (t, c) in enumerate(zip(self.text.split(), conf))]
        return Transcript(words=words, language="en", scored=self.scored, engine="fake", model=self.model_name,
                          timings_ms={"wall": 1.0})

    def close(self):
        pass


def _run(*texts):
    members = [(f"m{i}", t if isinstance(t, Fake) else Fake(t)) for i, t in enumerate(texts)]
    return EnsembleEngine(members).transcribe(TranscribeRequest(pcm=np.zeros(16000, np.float32), language="en"))


def test_spoken_keys():
    assert spoken_keys("2026") == ["twenty", "twenty", "six"]
    assert spoken_keys("1.5") == ["one", "point", "five"]
    assert spoken_keys("3:30") == ["three", "thirty"]
    assert spoken_keys("1,500") == ["one", "thousand", "five", "hundred"]
    assert spoken_keys("Uh,") == ["um"] and spoken_keys("...") == []


@pytest.mark.parametrize("texts, text", [
    (("the parcel arrives on thursday", "the parcel arrived on thursday", "the parcel arrived on thursday"),
     "the parcel arrived on thursday"),
    (("so the train was late", "the train was late", "the train was late"), "the train was late"),
    (("we packed the green tent", "we packed the clean tent", "we packed the queen tent"), "we packed the green tent"),
    (("Okay, let's go.", "ok lets go", "Okay. Let's go!"), "Okay, let's go."),
    (("pay 123 dollars", "pay 224 dollars", "pay 233 dollars"), "pay 123 dollars"),
    (("buy 2 and 4 more", "buy 2 and 3 more", "buy 5 and 3 more"), "buy 2 and 3 more"),
    (("we need 12 chairs", "we need twelve chairs", "we need 20 chairs"), "we need 12 chairs"),
    (("and then she said चलो अभी घर चलते हैं okay fine", "and then she said tell me okay fine",
      "and then she said hello okay fine"), "and then she said चलो अभी घर चलते हैं okay fine"),
])
def test_the_vote(texts, text):
    assert _run(*texts).text == text


def test_empty_and_failing_members_abstain_and_all_failing_raises():
    t = _run("good morning dear Oskar", "", "good morning dear")
    assert t.text == "good morning dear Oskar" and t.members["m1"] == ""
    assert _run("", "do not deploy", Fake("x", fail=True)).text == "do not deploy"
    assert _run("", "", "").words == []
    t = _run(Fake("lights off at ten"), Fake("", fail=True), Fake("lights off at ten"))
    assert t.text == "lights off at ten" and t.members["m1"].startswith("<failed")
    with pytest.raises(RuntimeError, match="every ensemble member failed"):
        _run(Fake("", fail=True), Fake("", fail=True))


def test_confidence_and_real_times():
    t = _run(Fake("send the report now"),
             Fake("send the record now", scored=True, quality=2, conf=[0.9, 0.95, 0.4, 0.99]),
             Fake("send the report now"))
    assert t.scored and t.text == "send the report now"
    c = {w.text: w.conf for w in t.words}
    assert c["send"] == pytest.approx(0.9) and c["report"] == pytest.approx(2 / 3) and c["now"] == pytest.approx(0.99)
    t2 = _run(Fake("water all the plants"), Fake("water the plants", quality=2), Fake("water all the plants"))
    s = [(w.start_ms, w.end_ms) for w in t2.words]
    assert s[0] == (1000, 1250) and s[2] == (1300, 1550) and 1250 <= s[1][0] <= s[1][1] <= 1300


def test_ensemble_profile_validation_and_registry_reuse(tmp_path, monkeypatch):
    def settings(**profiles):
        raw = {"profiles": {"english": {"model": "p.gguf"}, "english-qwen3": {"model": "q.gguf"},
                            "english-whisper": {"model": "w.gguf"},
                            "remote": {"engine": "openai_compat", "model": "x", "base_url": "http://h/v1"}, **profiles}}
        s = Settings.model_validate(raw)
        s.data_dir = s.models_dir = tmp_path
        return s

    ens_cfg = {"engine": "ensemble", "members": ["english-qwen3", "english", "english-whisper"], "language": "en"}
    with pytest.raises(ValidationError, match="unknown member"):
        settings(ens={**ens_cfg, "members": ["english", "nope"]})
    with pytest.raises(ValidationError, match="members must be"):
        settings(ens={**ens_cfg, "members": ["english", "remote"]})
    with pytest.raises(ValidationError, match="at least two"):
        ProfileConfig(engine="ensemble", members=["english"])

    reg = EngineRegistry(settings(ens=ens_cfg))
    built, real = [], EngineRegistry._build

    def build(self, prof):
        if prof.engine == "ensemble":
            return real(self, prof)
        built.append(prof.model)
        return Fake("hello there", model=prof.model)

    monkeypatch.setattr(EngineRegistry, "_build", build)
    english = reg.get("english")
    ens = reg.get("ens")
    assert isinstance(ens, EnsembleEngine) and ens.members[1][1] is english
    assert sorted(built) == ["p.gguf", "q.gguf", "w.gguf"]
