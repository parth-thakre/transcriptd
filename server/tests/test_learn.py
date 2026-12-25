"""Learning from edits made after a dictation is inserted (learn.py, POST /v1/dictations/{id}/edited)."""

from tests.helpers import save_take, wav_bytes
from transcriptd import learn
from transcriptd.db import Dictation

SAID = ("so like I want to move the standup to Thursday because Wednesday is packed and also the "
        "client call is at 3 so yeah Thursday works better I think")
SENT = "I want to move the standup to Thursday: Wednesday is packed and the client call is at 3."


def test_locate_and_diff():
    assert learn.locate("Meet me at the station at 5. Bring the blue bag.",
                        "hey!! Meet me at the old station at 5. Bring the red bag. see you") == \
        "Meet me at the old station at 5. Bring the red bag."
    assert learn.locate("Ask Priya about the invoice tonight.", "hey Ask Riya about the bill tonight! bye") == \
        "Ask Riya about the bill tonight!"
    d = learn.diff("I watched the Ganesh Kumar video honestly yesterday",
                   "I watched the Gyanesh Kumar video yesterday and loved it")
    assert d.swaps == [("Ganesh", "Gyanesh")] and d.deleted == ["honestly"] and d.added == ["and", "loved", "it"]
    assert not learn.diff("Same text.", "same text").changed


def test_preferences_and_examples():
    rows = [
        ("so honestly I think it works", "Honestly, I think it works.", "I think it works."),
        ("honestly the build is fine", "Honestly, the build is fine.", "The build is fine."),
        ("it is honestly done", "It is honestly done.", "It is done."),
        ("it is basically ready", "It is ready.", "It is basically ready."),
        ("we are basically there", "We are there.", "We are basically there."),
        ("not now", "Not now.", "Now."), ("not yet", "Not yet.", "Yet."), ("not here", "Not here.", "Here."),
    ]
    p = learn.preferences(rows)
    assert p.cut == ["honestly"] and p.keep == ["basically"]
    invented = "I want to move the standup to Thursday at 10: Wednesday is packed and the client call is at 3."
    assert learn.examples([(SAID, "typed", invented), (SAID, "typed", SENT), (SAID, SENT, SENT)]) == [(SAID, SENT)]


def test_edited_endpoint_learns_vocab_and_enforces_window_contract(client):
    for did in (save_take(client), save_take(client)):
        r = client.post(f"/v1/dictations/{did}/edited", json={
            "final_text": "fyi Never merge Kubernetes ok?", "inserted_text": "Never merge cooper netties",
            "app": "com.whatsapp", "reason": "sent"})
        assert r.status_code == 200
        j = r.json()
        assert j["changed"] and j["edited_text"] == "Never merge Kubernetes"
        assert j["swaps"][0]["heard"] == "cooper netties" and j["swaps"][0]["meant"] == "Kubernetes"
    assert j["swaps"][0].get("learned")
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["text"] == "Never merge Kubernetes"
    assert client.post("/v1/dictations/999/edited", json={"final_text": "x"}).status_code == 404

    did = save_take(client)
    r = client.post(f"/v1/dictations/{did}/edited", json={"final_text": None, "inserted_text": "Never merge Kubernetes"})
    assert r.status_code == 200 and r.json()["changed"] is False
    window = "x " * 1000 + "Never merge Kubernetes" + " y" * 989
    assert len(window) == 4000
    assert client.post(f"/v1/dictations/{did}/edited", json={"final_text": window}).status_code == 200
    assert client.post(f"/v1/dictations/{did}/edited", json={"final_text": window + "z"}).status_code == 422


def test_deleting_a_dictation_drops_it_from_learned_examples(client):
    st = client.app.state
    with st.db.session() as s:
        d = Dictation(raw_text=SAID, text="typed", result_json='{"style": "ramble"}')
        s.add(d)
        s.commit()
        s.refresh(d)
        did = d.id
    assert client.post(f"/v1/dictations/{did}/edited", json={"final_text": SENT, "inserted_text": "typed"}).status_code == 200
    assert st.pipeline.learned()[1] == [(SAID, SENT)]
    assert client.delete(f"/v1/dictations/{did}").status_code == 204
    assert st.pipeline.learned()[1] == []
