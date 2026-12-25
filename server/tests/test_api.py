import json

import numpy as np

from tests.helpers import save_take, wav_bytes


def test_auth_required(client):
    assert client.get("/v1/health", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_transcribe_file_and_vocab_and_correction_loop(client):
    # Guard the published OpenAPI operationId for /v1/corrections.
    assert client.app.openapi()["paths"]["/v1/corrections"]["post"]["operationId"] == "add_correction_v1_corrections_post"

    r = client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}, data={"save": "true"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["text"] == "Never merge cooper netties"
    did = j["dictation_id"]

    r = client.post("/v1/corrections", json={"heard": "cooper netties", "meant": "Kubernetes", "dictation_id": did})
    assert r.json()["suggest"] is True

    r = client.post("/v1/vocab", json={"term": "Kubernetes", "heard_as": ["cooper netties"], "added_from": "overlay_edit"})
    assert r.status_code == 201
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).json()["text"] == "Never merge Kubernetes"

    # A second correction for a known term learns silently into the one canonical term.
    r = client.post("/v1/corrections", json={"heard": "Cube or Netties", "meant": "kubernetes"})
    assert r.json()["suggest"] is False and r.json()["reason"] == "learned heard_as" and r.json()["learned"]
    [term] = client.get("/v1/vocab").json()
    assert term["term"] == "Kubernetes" and term["heard_as"] == ["cooper netties", "cube or netties"]

    client.post("/v1/vocab/suppress", json={"word": "foo"})
    assert client.post("/v1/corrections", json={"heard": "fool", "meant": "foo"}).json()["reason"] == "suppressed"
    assert client.get("/v1/dictations").json()[0]["id"] == did


def test_vocab_import_export(client):
    r = client.post("/v1/vocab/import", json={"text": "Parth | parth thakre\nHyprland | | hyper land, hip land\n"})
    assert r.json()["added"] == 2
    assert "Hyprland |  | hip land, hyper land" in client.get("/v1/vocab/export").text


def test_dictate_websocket(client):
    with client.websocket_connect(f"/v1/dictate?token={client.app.state.settings.token}") as ws:
        ws.send_text(json.dumps({"type": "start", "profile": "english", "app_hint": "test",
                                 "context": {"app": "test", "before": "Note:", "after": ""}}))
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(np.zeros(16000, dtype="<i2").tobytes())
        ws.send_text(json.dumps({"type": "end"}))
        j = ws.receive_json()
        assert j["type"] == "final" and j["text"] == "Never merge cooper netties"
        assert j["insert_text"] == " never merge cooper netties "
        assert j["dictation_id"] and [e["reason"] for e in j["edits"]] == ["filler"]


def test_readback_corrections_auto_learn_and_skip_protected_or_common_words(client):
    r = client.post("/v1/corrections", json={"heard": "hyper land", "meant": "Hyprland", "source": "readback"})
    assert r.json() == {"suggest": False, "reason": "recorded", "term": "Hyprland", "times_seen": 1}
    r = client.post("/v1/corrections", json={"heard": "hyperland", "meant": "Hyprland", "source": "readback"}).json()
    assert r["reason"] == "auto-learned" and r["learned"] is True
    terms = {t["term"]: t for t in client.get("/v1/vocab").json()}
    assert sorted(terms["Hyprland"]["heard_as"]) == ["hyper land", "hyperland"]
    assert client.post("/v1/corrections", json={"heard": "now", "meant": "not", "source": "readback"}).json()["reason"] == "protected word"
    assert client.post("/v1/corrections", json={"heard": "to", "meant": "Kubernetes", "source": "phone_edit"}).json() == {
        "suggest": False, "reason": "common word"}


def test_restyle_and_delete_dictation(client):
    j = client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")},
                    data={"save": "true", "style": "message", "llm": "false", "app_hint": "phone"}).json()
    assert j["style"] == "message" and j["text"] == "Never merge cooper netties."
    did = j["dictation_id"]
    health = client.get("/v1/health").json()
    assert health["ok"] and {s["name"] for s in health["styles"]} >= {"auto", "message", "note", "email"}

    r = client.post(f"/v1/dictations/{did}/restyle", json={"style": "auto", "llm": False})
    assert r.status_code == 200 and r.json()["text"] == "Never merge cooper netties" and r.json()["dictation_id"] == did
    assert client.get(f"/v1/dictations/{did}").json()["result"]["style"] == "auto"

    assert client.delete(f"/v1/dictations/{did}").status_code == 204
    assert client.get(f"/v1/dictations/{did}").status_code == 404
    assert client.post(f"/v1/dictations/{did}/restyle", json={"style": "auto"}).status_code == 404


def test_phone_app_is_served_without_a_token(client):
    client.headers.pop("Authorization")
    assert client.get("/", follow_redirects=False).headers["location"] == "/m/"
    page = client.get("/m/")
    assert page.status_code == 200 and "app.js" in page.text and page.headers["cache-control"] == "no-cache"
    assert client.get("/m/manifest.webmanifest").headers["content-type"].startswith("application/manifest+json")
    assert client.get("/v1/health").status_code == 401


def test_upload_fallback_takes_the_same_context_as_the_socket(client):
    ctx = json.dumps({"app": "com.google.android.apps.messaging", "before": "hello", "after": ""})
    j = client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")},
                    data={"llm": "false", "context": ctx}).json()
    assert j["insert_text"].startswith(" never")
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}, data={"context": "[1]"}).status_code == 400


def test_takes_are_kept_with_their_audio_stats_and_client_reports(client):
    client.app.state.settings.keep_dictation_audio = True
    t = np.arange(16000) / 16000
    tone = (0.3 * np.sin(2 * np.pi * 440 * t) * (t > 0.5)).astype(np.float32)
    j = client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(tone), "audio/wav")}, data={"save": "true"}).json()
    a = j["audio"]
    assert a["speech_db"] > -15 and a["snr_db"] > 60 and 480 <= a["lead_ms"] <= 520
    did = j["dictation_id"]
    wav = client.app.state.settings.data_dir / "dictations" / f"{did}.wav"
    assert wav.exists()

    assert client.post("/v1/telemetry", json={"client": "android", "dictation_id": did, "outcome": "typed in"}).status_code == 201
    assert client.post("/v1/telemetry", json=[1]).status_code == 400
    assert client.post("/v1/telemetry", content=b"{" + b" " * 70_000 + b"}").status_code == 413
    rows = client.get("/v1/telemetry").json()
    assert rows[0]["dictation"]["raw_text"] == "never um merge cooper netties"

    assert client.delete(f"/v1/dictations/{did}").status_code == 204
    assert not wav.exists() and client.get("/v1/telemetry").json()[0]["dictation_id"] is None


def test_deleting_dictation_and_vocab_cascades_edits_and_corrections(client):
    from sqlmodel import select

    from transcriptd.db import Correction, DictationEdit

    did = save_take(client)
    assert client.post(f"/v1/dictations/{did}/edited", json={"final_text": "private: Never merge Kubernetes"}).status_code == 200
    with client.app.state.db.session() as s:
        assert len(s.exec(select(DictationEdit).where(DictationEdit.dictation_id == did)).all()) == 1
    assert client.delete(f"/v1/dictations/{did}").status_code == 204
    with client.app.state.db.session() as s:
        assert s.exec(select(DictationEdit)).all() == []

    client.post("/v1/corrections", json={"heard": "cooper netties", "meant": "Kubernetes"})
    client.post("/v1/corrections", json={"heard": "post gress", "meant": "Postgres"})
    tid = client.post("/v1/vocab", json={"term": "kubernetes"}).json()["id"]
    assert client.delete(f"/v1/vocab/{tid}").status_code == 204
    assert client.get("/v1/vocab").json() == []
    with client.app.state.db.session() as s:
        assert [c.meant for c in s.exec(select(Correction)).all()] == ["Postgres"]


def test_a_deleted_dictations_id_is_never_given_to_the_next_take(client):
    from sqlmodel import select

    from transcriptd.db import DictationEdit

    first, newest = save_take(client), save_take(client)
    assert client.delete(f"/v1/dictations/{newest}").status_code == 204
    assert save_take(client) > newest > first
    assert client.post(f"/v1/dictations/{newest}/edited", json={"final_text": "private: Never merge Kubernetes"}).status_code == 404
    with client.app.state.db.session() as s:
        assert s.exec(select(DictationEdit)).all() == []
