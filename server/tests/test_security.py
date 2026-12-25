"""Auth, WebSocket tickets, cross-origin checks for tailnet identity, request limits, log
redaction and on-disk permissions (api/deps.py, app.py, cli.py, config.py)."""

import io
import json
import logging
import os
import stat

import numpy as np
import pytest
import soundfile as sf
from starlette.websockets import WebSocketDisconnect

from tests.helpers import FakeEngine, wav_bytes, words
from transcriptd import cli
from transcriptd.api import deps
from transcriptd.config import Settings, _ensure_token


def _ws_close_code(client, url, **kw) -> int:
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(url, **kw) as ws:
        ws.receive_json()
    return exc.value.code


def _dictate_once(ws):
    ws.send_text(json.dumps({"type": "start", "profile": "english"}))
    assert ws.receive_json()["type"] == "ready"
    ws.send_bytes(np.zeros(16000, dtype="<i2").tobytes())
    ws.send_text(json.dumps({"type": "end"}))
    return ws.receive_json()


# -- WebSocket tickets and auth -----------------------------------------------------------


def test_a_ws_ticket_opens_one_socket_once(client):
    j = client.post("/v1/ws-ticket").json()
    assert j["expires_in"] == 60 and len(j["ticket"]) >= 32
    client.headers.pop("Authorization")
    with client.websocket_connect(f"/v1/dictate?ticket={j['ticket']}") as ws:
        assert _dictate_once(ws)["type"] == "final"
    assert _ws_close_code(client, f"/v1/dictate?ticket={j['ticket']}") == 4401  # single use
    assert _ws_close_code(client, "/v1/dictate?ticket=made-up") == 4401
    assert _ws_close_code(client, "/v1/dictate") == 4401
    assert client.post("/v1/ws-ticket").status_code == 401


def test_ws_tickets_expire_and_stay_bounded(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(deps.time, "monotonic", lambda: now[0])
    store = deps.TicketStore(ttl_s=60, max_live=3)
    issued = [store.issue() for _ in range(5)]
    assert len(store._live) == 3 and not store.redeem(issued[0])
    now[0] += 59
    assert store.redeem(issued[-1]) and not store.redeem(issued[-1])
    now[0] += 2
    assert not store.redeem(issued[-2]) and not store.redeem(None) and not store.redeem("")


def test_the_token_in_the_ws_url_still_works_for_older_clients(client):
    token = client.headers.pop("Authorization")[7:]
    with client.websocket_connect(f"/v1/dictate?token={token}") as ws:
        assert _dictate_once(ws)["type"] == "final"


# -- tailnet identity must not be usable cross-site or via DNS rebinding ------------------


TS = "box.example.ts.net"


@pytest.mark.parametrize("origin, host, scheme, ok", [
    (None, "testserver", "http", True),
    ("http://testserver", "testserver", "http", True),
    (f"https://{TS}", f"{TS}:443", "https", True),
    (f"https://{TS}", TS, "wss", True),
    (f"https://{TS}:7443", "BOX.example.ts.net:7443", "https", True),
    (f"https://{TS}", TS, "http", False),
    (f"http://{TS}:7443", f"{TS}:7443", "wss", False),
    ("http://100.64.0.1:7412", "100.64.0.1:7411", "http", False),
    ("https://evil.example", TS, "https", False),
    ("null", "testserver", "http", False),
    ("http://testserver", None, "http", False),
    ("http://testserver:99999", "testserver", "http", False),
])
def test_same_origin(origin, host, scheme, ok):
    assert deps.same_origin(origin, host, scheme) is ok


def test_host_allowed():
    for host in ("100.64.0.1:7411", "[fd7a:115c:a1e0::1]:7411", "127.0.0.1:7411", "localhost:7411",
                 "box.tail1234.ts.net", "box.tail1234.ts.net.:7443"):
        assert deps.host_allowed(host, []), host
    for host in ("evil.example:7411", "ts.net.evil.example", "evil-ts.net", "box", "", None, "100.64.0.1:99999"):
        assert not deps.host_allowed(host, []), host
    assert deps.host_allowed("box:7411", ["box"]) and deps.host_allowed("Box.LAN", ["box.lan"])


@pytest.fixture
def tailnet_client(client, monkeypatch):
    monkeypatch.setattr(deps.tailnet, "trusted", lambda ip, users: True)
    client.app.state.settings.tailnet_auth = True
    client.app.state.settings.allowed_hosts = ["testserver"]
    token = client.headers.pop("Authorization")
    return client, token


def test_tailnet_identity_refuses_dns_rebinding(tailnet_client):
    client, token = tailnet_client
    client.app.state.settings.allowed_hosts = []
    rebound = {"Host": "evil.example:17499", "Origin": "http://evil.example:17499"}
    assert client.post("/v1/ws-ticket", headers=rebound).status_code == 403
    assert client.get("/v1/dictations", headers={"Host": "evil.example:17499"}).status_code == 403
    assert _ws_close_code(client, "/v1/dictate", headers=rebound) == 1008
    for host in ("100.64.0.1:17499", "box.tail1234.ts.net:17499", "localhost:17499"):
        assert client.post("/v1/ws-ticket", headers={"Host": host, "Origin": f"http://{host}"}).status_code == 200, host
    with client.websocket_connect("/v1/dictate", headers={"Host": "100.64.0.1:17499"}) as ws:
        assert _dictate_once(ws)["type"] == "final"
    client.app.state.settings.allowed_hosts = ["evil.example"]
    assert client.post("/v1/ws-ticket", headers=rebound).status_code == 200
    client.app.state.settings.allowed_hosts = []
    assert client.post("/v1/ws-ticket", headers={**rebound, "Authorization": token}).status_code == 200


def test_tailnet_identity_refuses_other_sites_http_and_ws(tailnet_client):
    client, token = tailnet_client
    body = {"term": "Hyprland"}
    evil = {"Origin": "https://evil.example"}
    assert client.post("/v1/vocab", json=body).status_code == 201
    assert client.post("/v1/vocab", json=body, headers={"Origin": "http://testserver"}).status_code == 201
    assert client.post("/v1/vocab", json=body, headers=evil).status_code == 403
    assert client.delete("/v1/vocab/1", headers={"Origin": "null"}).status_code == 403
    assert client.post("/v1/vocab", json=body, headers={"Origin": "https://testserver:80"}).status_code == 403
    assert client.post("/v1/vocab", json=body, headers={**evil, "Authorization": token}).status_code == 201
    assert _ws_close_code(client, "/v1/dictate", headers=evil) == 1008
    mid = client.post("/v1/meetings", json={}).json()["id"]
    assert _ws_close_code(client, f"/v1/meetings/{mid}/stream", headers=evil) == 1008
    with client.websocket_connect("/v1/dictate", headers={"Origin": "http://testserver"}) as ws:
        assert _dictate_once(ws)["type"] == "final"
    with client.websocket_connect("/v1/dictate", headers={**evil, "Authorization": token}) as ws:
        assert _dictate_once(ws)["type"] == "final"


# -- upload and dictation limits ----------------------------------------------------------


def test_oversized_uploads_are_refused(client):
    client.app.state.settings.max_upload_mb = 16 / 1024  # 16 KB
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}).status_code == 413
    data = wav_bytes()

    def chunks():
        for i in range(0, len(data), 4096):
            yield data[i:i + 4096]

    assert client.post("/v1/vocab/import", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(0.2), "audio/wav")}).status_code == 200


def test_dictation_length_limits_enforced(client):
    client.app.state.settings.max_dictation_seconds = 1
    with client.websocket_connect("/v1/dictate") as ws:
        ws.send_text(json.dumps({"type": "start", "profile": "english"}))
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(np.zeros(16000, dtype="<i2").tobytes())
        ws.send_bytes(np.zeros(1600, dtype="<i2").tobytes())
        assert ws.receive_json() == {"type": "error", "message": "utterance too long"}
    client.app.state.settings.max_dictation_seconds = 2
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(3), "audio/wav")}).status_code == 413
    buf = io.BytesIO()
    sf.write(buf, np.zeros((16000 * 60, 2), dtype=np.float32), 16000, format="FLAC")
    assert client.post("/v1/transcribe", files={"file": ("a.flac", buf.getvalue(), "audio/flac")}).status_code == 413
    assert client.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(1.5), "audio/wav")}).status_code == 200


# -- logs, proxy headers, bind address, permissions, secure_delete ------------------------


def test_tokens_and_tickets_are_redacted_from_access_logs():
    assert cli.redact_secrets("/v1/dictate?token=abc123") == "/v1/dictate?token=***"
    assert cli.redact_secrets("/v1/dictate?profile=en&ticket=x-y_z&b=1") == "/v1/dictate?profile=en&ticket=***&b=1"
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', (
        "100.64.0.1:5000", "GET", "/v1/meetings/1/stream?token=s3cret", "1.1", 101), None)
    assert cli.RedactSecrets().filter(rec)
    assert "s3cret" not in rec.getMessage() and "token=***" in rec.getMessage()
    cfg = cli.uvicorn_log_config()
    assert cfg["filters"]["redact_secrets"]["()"] is cli.RedactSecrets
    assert all("redact_secrets" in h["filters"] for h in cfg["handlers"].values())


def test_forwarded_headers_are_ignored_unless_trusted(tmp_path, monkeypatch):
    import uvicorn
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    cfg = tmp_path / "config.toml"
    cfg.write_text(f'data_dir = "{tmp_path}"\nmodels_dir = "{tmp_path}"\n')
    for k in ("TRANSCRIPTD_DATA_DIR", "TRANSCRIPTD_MODELS_DIR", "TRANSCRIPTD_HOST", "TRANSCRIPTD_PORT"):
        monkeypatch.delenv(k, raising=False)
    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: runs.append((app, kw)))
    assert cli.main(["--config", str(cfg), "serve", "--port", "17499"]) == 0
    app, kw = runs[-1]
    assert kw["proxy_headers"] is False and kw["port"] == 17499
    config = uvicorn.Config(app, **kw)
    config.load()
    assert not isinstance(config.loaded_app, ProxyHeadersMiddleware)

    cfg.write_text(cfg.read_text() + "trust_proxy_headers = true\n")
    cli.main(["--config", str(cfg), "serve"])
    assert runs[-1][1]["proxy_headers"] is True


def test_the_server_listens_on_loopback_by_default(monkeypatch):
    monkeypatch.delenv("TRANSCRIPTD_HOST", raising=False)
    assert Settings().host == "127.0.0.1"


def test_the_token_file_is_owner_only_from_the_start(tmp_path):
    old = os.umask(0)
    try:
        tok = _ensure_token(tmp_path)
    finally:
        os.umask(old)
    f = tmp_path / "token"
    assert f.read_text() == tok and stat.S_IMODE(f.stat().st_mode) == 0o600
    f.chmod(0o644)
    assert _ensure_token(tmp_path) == tok and stat.S_IMODE(f.stat().st_mode) == 0o600


def test_the_data_dir_database_and_audio_are_owner_only(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from transcriptd.app import create_app

    data = tmp_path / "data"
    data.mkdir(mode=0o755)
    data.chmod(0o755)
    (data / "transcriptd.db").touch()
    (data / "transcriptd.db").chmod(0o644)
    monkeypatch.setenv("TRANSCRIPTD_DATA_DIR", str(data))
    monkeypatch.setenv("TRANSCRIPTD_MODELS_DIR", str(tmp_path / "models"))
    old = os.umask(0o022)
    try:
        s = Settings.load(tmp_path / "nope.toml")
        s.keep_dictation_audio = True
        app = create_app(s)
        with TestClient(app) as c:
            app.state.registry._engines["english"] = FakeEngine(words("never merge"))
            c.headers["Authorization"] = f"Bearer {s.token}"
            did = c.post("/v1/transcribe", files={"file": ("a.wav", wav_bytes(), "audio/wav")}, data={"save": "true"}).json()["dictation_id"]
            mid = c.post("/v1/meetings", json={}).json()["id"]
            assert c.post(f"/v1/meetings/{mid}/audio?process=false",
                          files={"file": ("m.wav", wav_bytes(np.zeros((16000, 2), dtype=np.float32)), "audio/wav")}).status_code == 200
            mode = lambda p: stat.S_IMODE(p.stat().st_mode)
            assert mode(data) == 0o700 and mode(data / "dictations") == 0o700 and mode(data / "meetings") == 0o700
            files = [data / "transcriptd.db", data / "dictations" / f"{did}.wav", data / "meetings" / f"{mid}.wav",
                     *data.glob("transcriptd.db-*")]
            assert all(f.exists() for f in files[:3])
            assert {f.name: mode(f) for f in files} == {f.name: 0o600 for f in files}
    finally:
        os.umask(old)


def test_sqlite_overwrites_deleted_rows(tmp_path):
    from sqlalchemy import text

    from transcriptd.db import Database

    db = Database(tmp_path / "t.db")
    for _ in range(2):
        with db.engine.connect() as con:
            assert con.execute(text("PRAGMA secure_delete")).scalar() == 1
    db.engine.dispose()
