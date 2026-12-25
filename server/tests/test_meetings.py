import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.conftest import MODELS
from tests.helpers import FakeEngine, wav_bytes, words
from transcriptd.segmenter import StreamSegmenter
from transcriptd.vad import SileroVAD, ensure_model

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SILENT_WAV = wav_bytes(np.zeros((16000, 2), dtype=np.float32))


def _speech_with_gaps():
    """Public-domain JFK clip with 1 s of silence spliced in the middle for VAD splitting."""
    pcm, rate = sf.read(FIXTURES / "jfk.wav", dtype="float32")
    assert rate == 16000
    gap = np.zeros(16000, dtype=np.float32)
    half = len(pcm) // 2
    return np.concatenate([pcm[:half], gap, pcm[half:]]).astype(np.float32)


@pytest.fixture(scope="module")
def vad():
    return SileroVAD(ensure_model(MODELS))


def test_segmenter_splits_on_silence(vad):
    seg = StreamSegmenter(vad, min_silence_ms=400)
    pcm = _speech_with_gaps()
    out = []
    for i in range(0, len(pcm), 320):
        out.extend(seg.feed(pcm[i : i + 320]))
    out.extend(seg.flush())
    spans = [(s.start_ms, s.end_ms) for s in out]
    assert 2 <= len(out) <= 6, spans
    gap_start = len(pcm) // 2 * 1000 // 16000 - 500
    assert any(e <= gap_start + 700 for _, e in spans) and any(s >= gap_start + 300 for s, _ in spans), spans
    assert sum(e - s for s, e in spans) >= 8000, spans


@pytest.fixture
def client(client):
    client.app.state.registry._engines["english"] = FakeEngine(words("we will not ship before friday"))
    return client


def _speech_wav():
    pcm = _speech_with_gaps()[: 16000 * 5]
    return wav_bytes(np.stack([pcm, np.zeros_like(pcm)], axis=1))


def _stream_speech(ws) -> list[dict]:
    pcm = _speech_with_gaps()[: 16000 * 5]
    stereo = np.zeros(len(pcm) * 2, dtype="<i2")
    stereo[0::2] = (pcm * 32767).astype("<i2")
    for i in range(0, len(stereo), 640):
        ws.send_bytes(stereo[i : i + 640].tobytes())
    ws.send_text(json.dumps({"type": "end"}))
    got = [ws.receive_json()]
    while got[-1]["type"] != "ended":
        got.append(ws.receive_json())
    return got


def test_meeting_lifecycle_stream_and_upload(client):
    m = client.post("/v1/meetings", json={"title": "Standup"}).json()
    assert m["status"] == "recording"
    mid = m["id"]

    with client.websocket_connect(f"/v1/meetings/{mid}/stream?token={client.app.state.settings.token}") as ws:
        got = _stream_speech(ws)
    segs = [g for g in got if g["type"] == "segment"]
    assert segs and all(s["channel"] == "me" for s in segs)
    assert segs[0]["text"] == "We will not ship before friday"

    detail = client.get(f"/v1/meetings/{mid}").json()
    assert detail["status"] == "done" and len(detail["segments"]) == len(segs) and all(not s["final"] for s in detail["segments"])

    assert client.post(f"/v1/meetings/{mid}/audio", files={"file": ("m.wav", _speech_wav(), "audio/wav")}).status_code == 200
    detail = client.get(f"/v1/meetings/{mid}").json()
    assert detail["status"] == "done" and detail["segments"] and all(s["final"] for s in detail["segments"])

    assert "me: We will not ship before friday" in client.get(f"/v1/meetings/{mid}/transcript").text
    assert client.get("/v1/meetings", params={"q": "friday"}).json()[0]["id"] == mid
    assert client.post(f"/v1/meetings/{mid}/summarize").status_code == 400

    client.patch(f"/v1/meetings/{mid}", json={"notes": "hello"})
    assert client.get(f"/v1/meetings/{mid}").json()["notes"] == "hello"
    assert client.delete(f"/v1/meetings/{mid}").status_code == 204
    from sqlmodel import select

    from transcriptd.db import MeetingSegment

    with client.app.state.db.session() as s:
        assert s.exec(select(MeetingSegment).where(MeetingSegment.meeting_id == mid)).all() == []


def test_meeting_uploads_and_the_processing_queue_are_bounded(client):
    st = client.app.state
    mid = client.post("/v1/meetings", json={}).json()["id"]
    wav = st.settings.data_dir / "meetings" / f"{mid}.wav"

    st.settings.max_meeting_upload_mb = 32 / 1024  # 32 KB
    assert client.post(f"/v1/meetings/{mid}/audio", files={"file": ("m.wav", SILENT_WAV, "audio/wav")}).status_code == 413
    assert not wav.exists() and len(st.meeting_jobs) == 0
    st.settings.max_meeting_upload_mb = 500

    st.settings.max_queued_meetings = 1
    st.meeting_jobs.claim(9999, 1)
    r = client.post(f"/v1/meetings/{mid}/audio", files={"file": ("m.wav", SILENT_WAV, "audio/wav")})
    assert r.status_code == 429 and r.headers["retry-after"] == "60" and not wav.exists()
    assert client.post(f"/v1/meetings/{mid}/audio?process=false", files={"file": ("m.wav", SILENT_WAV, "audio/wav")}).status_code == 200
    assert client.post(f"/v1/meetings/{mid}/process").status_code == 429
    st.meeting_jobs.release(9999)

    st.meeting_jobs.claim(mid, 8)
    assert client.post(f"/v1/meetings/{mid}/process").status_code == 409
    st.meeting_jobs.release(mid)
    assert client.post(f"/v1/meetings/{mid}/audio", files={"file": ("m.wav", SILENT_WAV, "audio/wav")}).status_code == 200
    assert len(st.meeting_jobs) == 0


def test_deleting_a_meeting_removes_its_upload_files(client):
    st = client.app.state
    mid = client.post("/v1/meetings", json={}).json()["id"]
    folder = st.settings.data_dir / "meetings"
    folder.mkdir(exist_ok=True)
    wav, part = folder / f"{mid}.wav", folder / f".{mid}.wav.part"
    wav.write_bytes(b"saved")
    part.write_bytes(b"part")
    assert client.delete(f"/v1/meetings/{mid}").status_code == 204
    assert not wav.exists() and not part.exists()
    assert client.delete(f"/v1/meetings/{mid}").status_code == 404
