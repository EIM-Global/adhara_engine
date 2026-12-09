import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.llm import ScriptedLLM  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def make_client(tmp_path):
    clients = []

    def _make(turns=(), **overrides):
        s = Settings()
        s.data_dir = tmp_path / "data"
        s.demo_mode = False
        s.api_key = ""
        s.publisher = "file"
        s.web_research = False
        s.auto_publish_default = False
        for k, v in overrides.items():
            setattr(s, k, v)
        llm = ScriptedLLM(turns)
        c = TestClient(create_app(s, llm=llm))
        c.__enter__()
        clients.append(c)
        c.llm, c.settings = llm, s
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)
