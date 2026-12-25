import pytest

from transcriptd.cleanup import CleanupOptions, cleanup
from transcriptd.guard import GuardPolicy, guard, words_to_number

CUTS = GuardPolicy(allow_cuts=True)


def _accepted(res):
    return [e for e in res.edits if e.accepted]


def _rejected(res):
    return [e for e in res.edits if not e.accepted]


def _cut(raw, cleaned):
    return guard(raw, cleaned, CUTS)


def _styled(raw, layout):
    cleaned = cleanup(raw, CleanupOptions(ensure_terminal_punctuation=True, layout=layout))
    res = guard(raw, cleaned)
    assert not _rejected(res), _rejected(res)
    assert res.text == cleaned
    return res.text


def test_identity_passes_through_cleaned_casing_and_punctuation():
    res = guard("never merge a change like this", "Never merge a change like this.")
    assert res.text == "Never merge a change like this."
    assert res.edits == []


@pytest.mark.parametrize("raw, cleaned, text, reason", [
    ("never merge a change like this", "Merge a change like this.", "never merge a change like this.", "protected word deleted"),
    ("do not merge", "do now merge.", "do not merge.", "protected word changed"),
    ("deploy before friday please", "deploy friday please.", "deploy before friday please.", "protected word deleted"),
    ("यह नहीं चलेगा", "यह चलेगा।", "यह नहीं चलेगा।", "protected word deleted"),
    ("आम्ही जाणार नाही", "आम्ही जाणार आहोत.", "आम्ही जाणार नाही.", "protected word changed"),
    ("I will um not go", "I will now go.", "I will um not go.", "protected word changed"),
    ("send the red one", "send the one.", "send the red one.", "content word deleted"),
    ("merge it on tuesday", "merge it on thursday.", "merge it on tuesday.", "content word changed"),
])
def test_a_deleted_or_swapped_word_is_put_back(raw, cleaned, text, reason):
    res = guard(raw, cleaned)
    assert res.text == text
    assert [(e.reason, e.accepted) for e in res.edits] == [(reason, False)]


def test_insertion_is_dropped():
    res = guard("ship it", "please ship it now.")
    assert res.text == "ship it"
    assert all(e.kind == "insert" and not e.accepted for e in res.edits)


def test_filler_deletion_respects_policy():
    res = guard("so um I think uh we should go", "So I think we should go.")
    assert res.text == "So I think we should go."
    assert {e.reason for e in _accepted(res)} == {"filler"}
    res = guard("so um I think", "So I think.", GuardPolicy(allow_filler_deletion=False))
    assert "um" in res.text.split()


def test_stutter_collapse_accepted_but_not_for_protected():
    assert guard("I I think the the plan works", "I think the plan works.").text == "I think the plan works."
    res = guard("no no no do not do that", "no do not do that.")
    assert res.text.lower().split().count("no") == 3


def test_vocab_replacement_must_be_registered():
    assert "cooper netties" in guard("deploy to cooper netties", "deploy to Kubernetes.").text
    pol = GuardPolicy(vocab_replacements=frozenset({("cooper netties", "kubernetes"), ("1970 xt", "9070 xt")}))
    assert guard("deploy to cooper netties", "deploy to Kubernetes.", pol).text == "deploy to Kubernetes."
    assert guard("my 1970 XT PC", "My 9070 XT PC.", pol).text == "My 9070 XT PC."
    assert guard("I bought 1970 chairs", "I bought 9070 chairs.", pol).text == "I bought 1970 chairs."


def test_variants_scripts_and_cleanup_are_guardable():
    assert guard("a well known e mail", "a well-known e-mail.").text == "a well-known e-mail."
    assert guard("ज़रूर आना", "जरूर आना।").edits == []
    raw = "hello everyone आम्ही इथे x प्रोजेक्टबद्दल बोलण्यासाठी आलो आहोत"
    assert guard(raw, cleanup(raw)).edits == []
    raw2 = "um so I I never uh said that before"
    cleaned = cleanup(raw2, CleanupOptions(ensure_terminal_punctuation=True))
    res = guard(raw2, cleaned)
    assert res.text == "So I never said that before." and all(e.accepted for e in res.edits)


# -- numbers, signs and units --------------------------------------------------------------


def test_spoken_numbers_and_currency_to_digits():
    assert words_to_number(["twenty", "five"]) == 25
    assert words_to_number(["two", "thousand", "and", "six"]) == 2006
    assert words_to_number(["not", "five"]) is None
    res = guard("ship twenty five units by nine", "Ship 25 units by 9.")
    assert res.text == "Ship 25 units by 9." and {e.reason for e in res.edits} == {"number"}
    assert "twenty five" in guard("ship twenty five units", "Ship 52 units.").text
    assert guard("Do not forget the twenty-five dollars.", "Do not forget the $25.").text == "Do not forget the $25."
    assert guard("it costs two thousand rupees", "It costs ₹2000.").text == "It costs ₹2000."
    assert guard("about five percent", "About 5%.").text == "About 5%."
    assert "three hundred dollars" in guard("three hundred dollars", "$30.").text


def test_a_number_keeps_its_decimal_point_sign_and_unit():
    assert guard("take 1.5 units", "Take 15 units.").text == "Take 1.5 units."
    assert guard("it was -5 degrees", "It was 5 degrees.").text == "It was -5 degrees."
    assert guard("it was −5 degrees", "It was +5 degrees.").text == "It was −5 degrees."
    assert _cut("it was -5 degrees", "It was 5 degrees.").text == "It was -5 degrees."
    assert guard("give him .5 units", "Give him 5 units.").text == "Give him .5 units."
    assert guard("give him .5 units", "Give him 0.5 units.").text == "Give him 0.5 units."
    assert guard("it cost -$5 today", "It cost $5 today.").text == "It cost -$5 today."
    assert guard("set it to 1e-3 please", "Set it to 1e3 please.").text == "Set it to 1e-3 please."
    assert guard("the change is - 5 points", "The change is 5 points.").text == "The change is - 5 points."
    assert guard("the change is - 5 points", "The change is -5 points.").text == "The change is -5 points."
    assert guard("growth was 5 % this year", "Growth was 5 this year.").text == "Growth was 5 % this year."
    assert guard("growth was 5 % this year", "Growth was 5% this year.").text == "Growth was 5% this year."
    assert guard("pay $5 now", "Pay €5 now.").text == "Pay $5 now."
    assert guard("read pages 5-10", "Read pages 510.").text == "Read pages 5-10."
    assert guard("it costs 1,500 rupees", "It costs 1500 rupees.").text == "It costs 1500 rupees."


def test_number_boundaries_zeros_and_pounds_never_corrupt():
    assert guard("use code 007", "Use code 7.").text == "Use code 007."
    assert guard("keep 1 23 files", "Keep 123 files.").text == "Keep 1 23 files."
    assert guard("keep 0 23 files", "Keep 023 files.").text == "Keep 0 23 files."
    assert guard("in twenty twenty we launched", "In 40 we launched.").text == "In twenty twenty we launched."
    assert guard("the budget is 0 million dollars", "The budget is $1000000.").text == "The budget is 0 million dollars."
    assert guard("it weighs five pounds total", "It weighs £5 total.").text == "It weighs five pounds total."
    assert guard("the scores were twenty and five", "The scores were 25.").text == "The scores were twenty and five."


# -- layout and deterministic styles -------------------------------------------------------


def test_layout_bullets_breaks_and_word_smuggling():
    res = guard("first we ship on monday then we test on tuesday",
                "First, we ship on Monday.\n\n\nThen we test on Tuesday.")
    assert res.text == "First, we ship on Monday.\n\nThen we test on Tuesday." and res.edits == []
    res = guard("buy milk eggs and bread", "Buy:\n• milk\n- eggs\n* bread")
    assert res.text == "Buy:\n• milk\n- eggs\n• bread"
    assert [(e.raw, e.reason, e.accepted) for e in res.edits] == [("and", "list joiner", True)]
    assert _rejected(guard("buy milk and bread", "Buy milk bread."))[0].reason == "content word deleted"
    assert "or" in guard("bring milk or bread", "Bring:\n• milk\n• bread").text.split()
    res = guard("send it", "• send\n• it now")
    assert res.text == "• send\n• it" and _rejected(res)[0].reason == "word inserted"
    assert guard("we will not ship it", "We will\nnever ship it.").text == "We will\nnot ship it."


def test_note_and_email_layouts_pass_guard():
    assert _styled("um I need to buy milk, eggs and bread, and then call the dentist before Friday", "note") == (
        "I need to buy:\n• milk\n• eggs\n• bread\n\nAnd then call the dentist before Friday.")
    assert _styled("I went home, ate dinner and slept.", "note") == "I went home, ate dinner and slept."
    assert _styled("Hi John, I wanted to check if the report is ready. Thanks, Sam.", "email") == (
        "Hi John,\n\nI wanted to check if the report is ready.\n\nThanks,\nSam")


# -- ramble cuts (allow_cuts) --------------------------------------------------------------


def test_cuts_are_off_unless_asked_for():
    assert guard("So, like, I was thinking we go.", "I was thinking we go.").text == "So, like, I was thinking we go."


def test_verbal_tics_and_meaningful_so_like():
    res = _cut("Okay so um I need you to, like, look at it. So basically the thing is, you know, done.",
               "I need you to look at it. The thing is done.")
    assert res.text == "I need you to look at it. The thing is done."
    assert {e.reason for e in res.edits} == {"verbal tic", "verbal tic + filler"}
    assert _cut("give me like a song list", "give me a song list").text == "give me a song list"
    assert _cut("I like it a lot.", "I it a lot.").text == "I like it a lot."
    assert _cut("it looks like a bug", "it looks a bug").text == "it looks like a bug"
    assert _cut("I think so.", "I think.").text == "I think so."
    assert _cut("I live in Millbrook so I want a plan", "I live in Millbrook I want a plan").text == \
        "I live in Millbrook so I want a plan"


def test_false_starts_repeats_and_self_corrections():
    assert _cut("I was gonna, I want you to refactor it", "I want you to refactor it.").text == "I want you to refactor it."
    assert _cut("can you, can you add logs", "can you add logs").text == "can you add logs"
    assert _cut("I told him I would come", "I would come.").text == "I told him I would come."
    assert _cut("Meet at 7, actually 3 tomorrow.", "Meet at 3 tomorrow.").text == "Meet at 3 tomorrow."
    assert _cut("Send it to John, sorry, Mary.", "Send it to Mary.").text == "Send it to Mary."
    assert _cut("I actually did it", "did it").text == "I actually did it"


def test_trailed_off_half_sentence_and_retraction():
    said = ("So what I need you to set up is... Well, actually no, I don't want you to set up. "
            "I want you to do some research for me.")
    point = "I want you to do some research for me."
    assert _cut(said, point).text == point
    assert _cut("Send the invoice... no, I don't want to send it yet. Call Priya.", "Call Priya.").text == \
        "Send the invoice... no, I don't want to send it yet. Call Priya."
    assert _cut("Okay.", "").text == "Okay."


def test_cuts_never_take_protected_words_or_numbers():
    assert "never" in _cut("never merge a change like this", "merge a change like this.").text.lower()
    assert _cut("Meet me Tuesday, no, Wednesday.", "Meet me Wednesday.").text == "Meet me Tuesday, no, Wednesday."
    assert _cut("Do not deploy. Deploy it now.", "Deploy it now.").text == "Do not deploy. Deploy it now."
    assert _cut("only if the tests pass, you know, merge", "if the tests pass merge").text.startswith("only if")
    # A repeat may take a negation because it is said again.
    assert _cut("We will not ship it, we will not ship it.", "We will not ship it.").text == "We will not ship it."


def test_asides_and_thinking_aloud():
    said = ("I need you to fix the login page. My coffee went cold while I was typing this. "
            "It breaks on Safari when the password has a space in it.")
    clean = "I need you to fix the login page. It breaks on Safari when the password has a space in it."
    res = _cut(said, clean)
    assert res.text == clean and [e.reason for e in _accepted(res)] == ["aside"]
    assert _cut("This is a long ramble. Here we are.", "Here we are.").text == "This is a long ramble. Here we are."
    assert _cut("Fix the login page. You should look at the logs first. It breaks on Safari.",
                "Fix the login page. It breaks on Safari.").text == \
        "Fix the login page. You should look at the logs first. It breaks on Safari."
    run_on = "This is going to be a long ramble so buckle up but here we are I guess I am stuck on the login page"
    res2 = _cut(run_on, "I am stuck on the login page.")
    assert res2.text == "I am stuck on the login page." and {e.reason for e in _accepted(res2)} == {"thinking aloud"}


def test_lists_drop_joiners_and_reject_partial_lists():
    said = "so the steps are you open the app then you go to settings and then you turn on sync"
    out = "The steps are:\n1. Open the app.\n2. Go to settings.\n3. Turn on sync."
    assert _cut(said, out).text == out
    assert "don't" in _cut("pack the charger and don't pack the laptop and the hat",
                           "Pack:\n- the charger\n- pack the laptop\n- the hat").text
    partial = _cut("the steps are you open the app then you quickly go to settings then you turn on sync",
                   "The steps are:\n- Open the app.\n- Go to settings.\n- Turn on sync.")
    assert "\n" not in partial.text and "quickly" in partial.text
    bad_intro = _cut("I have done a lot this year like going from the march the strike and how the courts are slow",
                     "I have done a lot this year. Going from:\n- The march.\n- The strike.\n- How the courts are slow.")
    assert "\n" not in bad_intro.text and ":" not in bad_intro.text


def test_contractions_clock_times_and_meaning_guards():
    said = "I dont wanna change the server, we gonna ship the app and see if it get better, if it dont we look at the model"
    out = ("I don't want to change the server. We're going to ship the app and see if it gets better. "
           "If it doesn't, we look at the model.")
    assert _cut(said, out).text == out
    assert _cut("meet at five thirty pm", "meet at 5:30 pm").text == "meet at 5:30 pm"
    assert _cut("meet at 5 30", "meet at 5:13").text == "meet at 5 30"
    assert _cut("we fix the login page", "We fixed the login page.").text == "We fix the login page."
    assert _cut("delete the file", "Delete the files.").text == "Delete the file."
    assert _cut("I dont merge it", "I do merge it.").text == "I dont merge it."
