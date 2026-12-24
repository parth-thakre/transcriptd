from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.helpers import FakeEngine, words
from transcriptd.app import create_app
from transcriptd.asr.registry import EngineRegistry
from transcriptd.config import Settings
from transcriptd.db import Database
from transcriptd.pipeline import Pipeline

# Settings.load creates data_dir/models_dir and writes data_dir/token relative to the working
# directory before a fixture gets to point them at tmp. Pin both first, so a test run from any
# directory never writes outside tmp (models go to the gitignored server/models cache, which
# also keeps Silero VAD from being downloaded once per test).
MODELS = Path(__file__).resolve().parents[1] / "models"


@pytest.fixture(autouse=True)
def _isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIPTD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TRANSCRIPTD_MODELS_DIR", str(MODELS))


@pytest.fixture
def pipeline(tmp_path):
    s = Settings.load(tmp_path / "nope.toml")
    db = Database(tmp_path / "t.db")
    reg = EngineRegistry(s)
    return Pipeline(s, reg, db), reg, db


@pytest.fixture
def client(tmp_path):
    s = Settings.load(tmp_path / "nope.toml")
    app = create_app(s)
    with TestClient(app) as c:
        app.state.registry._engines["english"] = FakeEngine(words("never um merge cooper netties"))
        c.headers["Authorization"] = f"Bearer {s.token}"
        yield c
