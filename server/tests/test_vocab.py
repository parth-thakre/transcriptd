from rapidfuzz import fuzz

from transcriptd.asr.base import Word
from transcriptd.vocab.matcher import VocabEntry, VocabMatcher, replacement_pairs
from transcriptd.vocab.phonetic import phonetic_key, romanize


def _words(text, conf=0.5):
    return [Word(text=t, start_ms=i * 100, end_ms=i * 100 + 90, conf=conf) for i, t in enumerate(text.split())]


def test_phonetic_keys_collide_across_scripts():
    assert romanize("कुबरनेटीस").startswith("kuba")
    assert fuzz.ratio(phonetic_key("Kubernetes"), phonetic_key("कुबरनेटीस")) >= 70


def test_exact_learned_rule_and_trailing_punctuation():
    m = VocabMatcher([VocabEntry.build("Kubernetes", heard_as=["cooper netties"])])
    words, reps = m.apply(_words("deploy to cooper netties.", conf=0.99))
    assert " ".join(w.text for w in words) == "deploy to Kubernetes."
    assert reps[0].rule == "exact" and ("cooper netties", "kubernetes") in replacement_pairs(reps)


def test_phonetic_tiers_and_unscored_engine():
    m = VocabMatcher([VocabEntry.build("Parth"), VocabEntry.build("Hyprland")])
    _, reps = m.apply(_words("ask part about it", conf=0.99))
    assert reps == []  # common word, confident -> leave alone
    _, reps = m.apply(_words("ask part about it"), scored=False)
    assert reps == []  # unscored gets strong tier only
    unsure, reps = m.apply(_words("ask part about it", conf=0.6))
    assert unsure[1].text == "Parth" and reps[0].rule == "phonetic"
    strong, _ = m.apply(_words("I switched to hyperland yesterday", conf=0.99))
    assert strong[3].text == "Hyprland"


def test_digits_and_protected_words_never_corrupted():
    m = VocabMatcher([VocabEntry.build("i5"), VocabEntry.build("RTX 4070"),
                      VocabEntry.build("9070 XT", heard_as=["1970 XT"]),
                      VocabEntry.build("knot", heard_as=["not"])])
    for scored, conf in ((False, 1.0), (True, 0.3)):
        words, reps = m.apply(_words("an i7 laptop and an RTX 4060", conf=conf), scored=scored)
        assert " ".join(w.text for w in words) == "an i7 laptop and an RTX 4060" and reps == []
    words, _ = m.apply(_words("my 1970 XT PC"), scored=False)
    assert " ".join(w.text for w in words) == "my 9070 XT PC"
    words, reps = m.apply(_words("do not merge", conf=0.1))
    assert [w.text for w in words] == ["do", "not", "merge"] and reps == []
