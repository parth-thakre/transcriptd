"""Ramble style: a free rewrite, checked for invented and flipped facts (ramble.check)."""

from tests.helpers import finish
from transcriptd.context import DictationContext
from transcriptd.ramble import check

SAID = ("so um I have been thinking about the trip like we leave on Friday and I don't want to drive "
        "because the car is like twelve years old and anyway the hotel is in Jaipur and it costs 4000 a night")


def _ramble(p, rewrite):
    p.settings.cleanup.llm = True
    p.settings.llm.base_url = "http://fake"
    calls = []

    def rewriter(text, lists=True, ramble=False):
        calls.append((ramble, lists))
        return rewrite if ramble else text

    p.rewriter = rewriter
    return calls


def test_valid_rewrites_tangents_and_spoken_numbers_pass():
    assert check(SAID, "We leave on Friday and I don't want to drive, since the car is 12 years old. "
                       "The hotel is in Jaipur and costs 4000 a night.") == []
    tangent = ("I want to write about my home lab and how I turned the old MacBook into a server that runs all my "
               "small stuff or even M1 M2 MacBooks after the March release anyway let's not get into that but "
               "that's what I want to write about")
    assert check(tangent, "I want to write about my home lab and how I turned the old MacBook into a server that "
                          "runs all my small stuff.") == []
    assert check("the bill came in twenty twenty six and it hurt", "The bill came in 2026 and it hurt.") == []
    assert check("I was gonna say I don't know, actually I do know, it's the cache", "I do know: it's the cache.") == []


def test_invented_dropped_or_truncated_facts_fail():
    assert check(SAID, "We leave on Saturday and I don't want to drive. The hotel costs 4000 a night.")
    assert any("number" in p for p in check(SAID, "We leave on Friday. The hotel costs 5000 a night."))
    assert any("name" in p for p in check(SAID, "We leave on Friday. The hotel is in Mumbai."))
    assert any("don't" in p for p in check(SAID, "We leave on Friday and I want to drive. The hotel is in Jaipur "
                                                 "and costs 4000 a night."))
    assert check("the meeting is at 5 tomorrow", "The meeting is tomorrow.")
    assert check("ship it Friday", "Don't ship it until Friday.")
    long_said = "this is going to be a long ramble so buckle up but here we are I guess so I am a 22 year old and I like tea"
    assert any("too little" in p for p in check(long_said, "I'm 22."))


def test_ramble_pipeline_rewrite_fallback_chat_and_other_styles(pipeline):
    p, _, _ = pipeline
    calls = _ramble(p, "We leave on Friday and I don't want to drive.")
    r = finish(p, "so um we leave on Friday and like I don't want to drive I mean drive the car", style="ramble")
    assert r.text == "We leave on Friday and I don't want to drive."
    assert r.rewrite == {"used": True} and r.edits == [] and calls == [(True, True)]

    calls = _ramble(p, "We leave on Friday and I want to drive.")
    r = finish(p, "we leave on Friday and I don't want to drive", style="ramble")
    assert r.rewrite["used"] is False and r.rewrite["problems"] and "don't" in r.text
    assert calls == [(True, True), (False, True)]

    calls = _ramble(p, "I need three things:\n- eggs\n- milk\n- bread")
    r = finish(p, "I need three things eggs milk and bread", style="ramble",
                context=DictationContext.with_app(None, "com.whatsapp"))
    assert calls[0] == (True, False) and "\n-" not in r.text and r.rewrite == {"used": True}

    calls = _ramble(p, "Something else entirely.")
    r = finish(p, "we leave on Friday", style="auto")
    assert r.rewrite is None and all(not ramble for ramble, _ in calls)


def test_the_examples_in_the_prompt_pass_the_check():
    from transcriptd.llm import _RAMBLE_EXAMPLES

    for said, written, as_sentences in _RAMBLE_EXAMPLES:
        assert check(said, written) == []
        assert not as_sentences or check(said, as_sentences) == []


def test_negation_scope_polarity_and_indic_negations():
    assert any("don't" in p for p in check("don't deploy", "Deploy."))
    assert check("the answer is no", "The answer is yes.")
    assert check("we don't deploy on Fridays", "Fridays are for deploying.")
    assert check("ship it without the tests", "Ship it with the tests.")
    assert check("do not email or call the client about this", "Don't email the client about this. Call them.")
    assert check("is it ready no", "It's not ready.") == []
    assert check("I do not want to drive", "I don't want to drive.") == []
    assert check("mat karo deploy", "Karo deploy.")
    assert check("abhi deploy nahi karna hai", "Abhi deploy karna hai.")
    assert check("he nako karu", "He karu.")
    assert check("I bought a yoga mat and it is great", "I bought a yoga mat and it's great.") == []


def test_opposites_and_particles_cannot_flip_or_swap():
    assert any("refuse" in p for p in check("we demand a refund", "We refuse a refund."))
    assert check("they approved the budget", "They rejected the budget.")
    assert check("please enable the flag", "Please disable the flag.")
    assert check("so turn the flag off before the release", "Turn the flag on before the release.")
    assert check("ship everything except the logs", "Ship everything including the logs.")
    assert check("put it on the table and go up the stairs", "Put it on the table and go up the stairs.") == []
    said = "Reject the first request. Approve the last request."
    assert any("order" in p for p in check(said, "Approve the first request. Reject the last request."))
    assert check(said, "Approve the last request. Reject the first request.") == []
    assert any("opposite" in p for p in check("buy Apple, sell Tesla", "Sell Apple, buy Tesla."))
    assert check("buy Apple, sell Tesla", "Sell Tesla, buy Apple.") == []


def test_numbers_signs_and_units_in_ramble():
    assert check("it was -5 degrees", "It was 5 degrees.")
    assert check("take 1.5 units", "Take 15 units.")
    assert check("give him .5 units", "Give him 5 units.")
    assert check("give him .5 units", "Give him 0.5 units.") == []
    assert check("keep 1 23 files", "Keep 123 files.")
    assert check("set it to 1e-3 please", "Set it to 1e3.")
    assert check("the change is - 5 points", "The change is 5 points.")
    assert check("the change is - 5 points", "The change is -5 points.") == []
    assert check("growth was 5 % this year", "Growth was 5 this year.")
    assert check("growth was 5 % this year", "Growth was 5% this year.") == []
    assert check("it costs $5 now", "It costs €5 now.")
    assert check("it costs five dollars now", "It costs $5 now.") == []


def test_conditions_cannot_be_dropped_or_flipped():
    said = "Approve the budget if marketing agrees, and deploy if tests pass"
    assert check(said, "Approve the budget and deploy if tests pass.")
    assert check(said, "Deploy if tests pass. If marketing agrees, approve the budget.") == []
    assert check("deploy unless the tests fail", "Deploy if the tests fail.")
    assert check("deploy unless the tests fail", "Deploy if the tests don't fail.")
    assert check("deploy if the tests pass", "Deploy unless the tests pass.")
    assert check("ship it Friday unless the tests fail", "Ship it Friday unless the tests fail.") == []
