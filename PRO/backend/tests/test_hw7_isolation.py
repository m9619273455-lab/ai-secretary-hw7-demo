from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import AIConfigurationError, OpenAIProvider, build_provider
from app.config import get_settings
from app.main import create_app

from .conftest import FakeAI


def test_hw7_offline(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-value")
    with pytest.raises(AIConfigurationError):
        build_provider(get_settings())


def test_hw7_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///foreign.db")
    monkeypatch.setenv("STORAGE_DIR", "outside")
    settings = get_settings()
    storage = Path(__file__).resolve().parents[2] / "storage"
    assert settings.storage_dir == storage / "uploads"
    assert settings.database_url == "sqlite:///" + (storage / "hw7.db").as_posix()


@pytest.mark.parametrize(("configured", "expected"), [(None, "gpt-6.1-terra"), ("  selected-model  ", "selected-model"), (" ", "gpt-6.1-terra")])
def test_text_model_configuration_is_independent_from_ai_enablement(monkeypatch, configured, expected):
    if configured is None:
        monkeypatch.delenv("OPENAI_TEXT_MODEL", raising=False)
    else:
        monkeypatch.setenv("OPENAI_TEXT_MODEL", configured)
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-value")
    settings = get_settings()
    assert settings.openai_text_model == expected
    assert settings.openai_api_key is None


@pytest.mark.parametrize(("provider", "mode"), [
    (None, "disabled"), (FakeAI(), "offline"), (OpenAIProvider.__new__(OpenAIProvider), "live"),
])
def test_video_mode_reflects_attached_provider(settings, provider, mode):
    with TestClient(create_app(settings, ai_provider=provider)) as client:
        response = client.get("/api/video/processing-mode")
    assert response.status_code == 200
    assert response.json() == {"mode": mode}
    assert response.headers["Cache-Control"] == "no-store"
