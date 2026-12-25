import logging

import numpy as np

from tests.helpers import FakeEngine, finish, words
from transcriptd.asr.base import TranscribeRequest
from transcriptd.db import VocabTerm


def _install(reg, engine):
    reg._engines[reg.settings.default_profile] = engine


def _llm_on(p):
    p.settings.cleanup.llm = True
    p.settings.llm.base_url, p.settings.llm.model = "http://fake", "fake"


def test_end_to_end_keeps_negation_and_reports_edits(pipeline):
    p, reg, _ = pipeline
    _install(reg, FakeEngine(words("um never merge merge this before friday")))
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.text == "Never merge this before friday"
    assert r.raw_text == "um never merge merge this before friday"
    assert sorted(e.reason for e in r.edits) == ["filler", "stutter"] and all(e.accepted for e in r.edits)


def test_vocab_rule_flows_through_guard(pipeline):
    p, reg, db = pipeline
    with db.session() as s:
        t = VocabTerm(term="Kubernetes")
        t.heard_as = ["cooper netties"]
        s.add(t)
        s.commit()
    p.reload_vocab()
    _install(reg, FakeEngine(words("deploy it to cooper netties")))
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.text == "Deploy it to Kubernetes" and r.replacements[0].meant == "Kubernetes"


def test_low_confidence_and_unscored_engine(pipeline):
    p, reg, _ = pipeline
    take = words("send it to sam")
    take[-1].conf = 0.3
    _install(reg, FakeEngine(take))
    assert p.process(np.zeros(16000, dtype=np.float32)).low_confidence == [{"index": 3, "text": "sam", "conf": 0.3}]
    _install(reg, FakeEngine(words("send it", conf=0.0), scored=False))
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.low_confidence == [] and r.scored is False


def test_quiet_input_is_boosted_before_the_engine(pipeline):
    from transcriptd.audio import normalize_gain, rms_db, trim_trailing_silence

    rng = np.random.default_rng(1)
    whisper = (rng.standard_normal(16000) * 0.003).astype(np.float32)
    boosted, gain = normalize_gain(whisper)
    assert 15 < gain <= 30 and -26 < rms_db(boosted) < -18
    assert normalize_gain((rng.standard_normal(16000) * 0.1).astype(np.float32))[1] == 0.0
    assert len(trim_trailing_silence(whisper)) > 14000
    p, reg, _ = pipeline
    _install(reg, FakeEngine(words("do not merge")))
    r = p.process(whisper)
    assert r.timings_ms.get("gain_db", 0) > 15 and r.text == "Do not merge"


def test_llm_cleanup_is_guarded(pipeline):
    p, reg, _ = pipeline
    _llm_on(p)
    _install(reg, FakeEngine(words("we will not ship twenty five units before friday")))
    p.rewriter = lambda t, lists=True: "We will not ship 25 units before Friday."
    assert p.process(np.zeros(16000, dtype=np.float32)).text == "We will not ship 25 units before Friday."
    p.rewriter = lambda t, lists=True: "We will ship twenty five units after Friday."
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.text == "We will not ship twenty five units before Friday."
    assert [e.reason for e in r.edits if not e.accepted] == ["protected word deleted", "protected word changed"]

    def boom(_, lists):
        raise RuntimeError("down")

    p.rewriter = boom
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.text == "We will not ship twenty five units before friday" and "llm" in r.timings_ms


def test_llm_cleanup_never_changes_a_decimal_or_a_sign(pipeline):
    p, _, _ = pipeline
    _llm_on(p)
    p.rewriter = lambda t, lists=True: "Take 15 units at 5 degrees."
    r = finish(p, "take 1.5 units at -5 degrees")
    assert r.text == "Take 1.5 units at -5 degrees."
    assert sorted(e.raw for e in r.edits if not e.accepted) == ["-5", "1.5"]


def test_llm_ramble_cuts_are_on_by_default_and_checked(pipeline):
    p, reg, _ = pipeline
    _llm_on(p)
    _install(reg, FakeEngine(words("okay so I was gonna, I want you to not deploy before friday")))
    p.rewriter = lambda t, lists=True: "I want you to deploy on Friday."
    r = p.process(np.zeros(16000, dtype=np.float32))
    assert r.text == "I want you to not deploy before Friday."
    assert [e.reason for e in r.edits if e.accepted] == ["verbal tic + false start"]
    p.settings.cleanup.cuts = False
    p.rewriter = lambda t, lists=True: "I want you to not deploy before Friday."
    assert p.process(np.zeros(16000, dtype=np.float32)).text.startswith("okay so I was gonna, I want")


def test_chat_audio_engine_sends_base64_wav_and_spreads_words():
    import json as _json

    import httpx

    from transcriptd.asr.chat_audio import ChatAudioEngine

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["parts"] = _json.loads(request.content)["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '"never merge this"'}}]})

    e = ChatAudioEngine("http://fake/v1", "", "audio-chat")
    e._client = httpx.Client(transport=httpx.MockTransport(handler))
    t = e.transcribe(TranscribeRequest(pcm=np.zeros(16000 * 3, dtype=np.float32), language="en"))
    assert [w.text for w in t.words] == ["never", "merge", "this"] and t.scored is False and t.words[-1].end_ms == 3000
    assert seen["parts"][1]["type"] == "input_audio" and "language code 'en'" in seen["parts"][0]["text"]


def test_context_document_vocab_smart_join_and_script_profile(pipeline):
    from transcriptd.config import ProfileConfig
    from transcriptd.context import (
        DictationContext,
        document_terms,
        profile_for_context,
        smart_join,
    )

    ctx = DictationContext(app="Code", before="Ping Sanjay about the Hyprland config and", after="")
    assert set(document_terms(ctx)) == {"Sanjay", "Hyprland"}
    p, reg, _ = pipeline
    _install(reg, FakeEngine(words("tell sanjai to check hyper land today", conf=0.7)))
    r = p.process(np.zeros(16000, dtype=np.float32), context=ctx)
    assert r.text == "Tell Sanjay to check Hyprland today"
    assert r.insert_text == " tell Sanjay to check Hyprland today "
    assert smart_join("Hello", DictationContext(before='say "', after="world"), "hello") == "Hello "
    profiles = {"english": ProfileConfig(model="x", languages=["en"]), "multilingual": ProfileConfig(model="y", languages=["en", "hi", "mr"])}
    assert profile_for_context(DictationContext(before="आम्ही इथे प्रोजेक्टबद्दल बोलण्यासाठी आलो"), "english", profiles) == "multilingual"
    assert profile_for_context(DictationContext(before="plain english text here"), "english", profiles) == "english"


def test_note_style_and_restyle_reuse_raw_words_without_the_llm(pipeline):
    p, reg, _ = pipeline
    _llm_on(p)
    calls = []
    p.rewriter = lambda t, lists=True: calls.append(t) or t
    _install(reg, FakeEngine(words("um I need to buy milk, eggs and bread, and then call the dentist")))
    r = p.process(np.zeros(16000, dtype=np.float32), use_llm=False)
    assert r.style == "auto" and not calls
    again = p.restyle(r.to_dict(), "note", use_llm=False)
    assert again.style == "note" and again.raw_text == r.raw_text and not calls
    assert again.text == "I need to buy:\n• milk\n• eggs\n• bread\n\nAnd then call the dentist."
    assert p.restyle(r.to_dict(), "no-such-style").style == "auto" and calls


def test_info_logs_never_carry_the_dictation_text(pipeline, caplog):
    p, _, _ = pipeline
    _llm_on(p)
    p.rewriter = lambda t, lists=True, ramble=False: "We will ship zanzibar crates after Friday."
    with caplog.at_level(logging.DEBUG, logger="transcriptd"):
        r = finish(p, "we will not ship zanzibar crates before friday")
        finish(p, "we will not ship zanzibar crates before friday", style="ramble")
    assert r.text.startswith("We will not ship")
    info = [rec.getMessage() for rec in caplog.records if rec.levelno >= logging.INFO]
    assert any("guard reverted" in m for m in info) and any("ramble rewrite rejected" in m for m in info)
    assert not any(w in m.lower() for m in info for w in ("zanzibar", "crates", "friday", "ship", "before"))
    assert any("zanzibar" in rec.getMessage().lower() for rec in caplog.records if rec.levelno == logging.DEBUG)
