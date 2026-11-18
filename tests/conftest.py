from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        db_path=tmp_path / "test.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=True,
        llm_api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def blank_client(tmp_path):
    settings = Settings(
        db_path=tmp_path / "blank.db",
        artifact_dir=tmp_path / "artifacts",
        demo_seed=False,
        llm_api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.app_context = app.state.ctx
        yield test_client
