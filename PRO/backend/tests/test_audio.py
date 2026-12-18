from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from .conftest import register


def audio_bytes(name: str) -> bytes:
    if name.endswith(".wav"):
        return b"RIFF" + (36).to_bytes(4, "little") + b"WAVE" + b"fmt "
    if name.endswith(".m4a"):
        return b"\x00\x00\x00\x18ftypM4A "
    return b"ID3\x04\x00\x00\x00\x00\x00\x00"


def upload_audio(client, name="meeting.mp3"):
    return client.post(
        "/api/meetings/upload-audio",
        files={"file": (name, audio_bytes(name), "audio/mpeg")},
        data={"selected_type": "universal"},
    )


@pytest.fixture(autouse=True)
def fake_duration(monkeypatch):
    monkeypatch.setattr("app.audio.audio_duration_seconds", lambda path, ffprobe: 42)


@pytest.mark.parametrize("name", ["meeting.mp3", "meeting.wav", "meeting.m4a"])
def test_supported_audio_uploads_and_transcribes(client, name):
    register(client)
    response = upload_audio(client, name)
    assert response.status_code == 201
    body = response.json()
    assert body["source_type"] == "audio"
    assert body["original_filename"] == name
    assert body["audio_duration_seconds"] == 42
    assert body["status"] in {"material_uploaded", "transcribing", "transcription_ready"}
    current = client.get(f"/api/meetings/{body['id']}").json()
    assert current["status"] == "transcription_ready"
    assert "Расшифровка тестовой" in current["edited_text"]
    stored = Path(client.app.state.settings.storage_dir) / next(
        path.name for path in Path(client.app.state.settings.storage_dir).iterdir() if path.suffix == Path(name).suffix
    )
    assert stored.name != name


def test_audio_rejects_video_and_oversize(client):
    register(client)
    bad = client.post("/api/meetings/upload-audio", files={"file": ("movie.mp4", b"video", "video/mp4")})
    assert bad.status_code == 415
    # Settings is frozen by design; this isolated test app can still override its limit.
    object.__setattr__(client.app.state.settings, "max_audio_bytes", 2)
    too_big = upload_audio(client)
    assert too_big.status_code == 413


def test_audio_rejects_too_long_recording(client, monkeypatch):
    register(client)
    monkeypatch.setattr("app.audio.audio_duration_seconds", lambda path, ffprobe: 90 * 60 + 1)
    response = upload_audio(client)
    assert response.status_code == 413
    assert "90 минут" in response.json()["detail"]


def test_audio_without_api_key_keeps_uploaded_file(settings):
    from app.main import create_app
    from fastapi.testclient import TestClient
    app = create_app(settings, ai_provider=None)
    with TestClient(app) as no_key_client:
        register(no_key_client)
        response = upload_audio(no_key_client)
        meeting_id = response.json()["id"]
        current = no_key_client.get(f"/api/meetings/{meeting_id}").json()
        assert current["status"] == "processing_error"
        assert "API-ключ" in current["error_message"]


def test_audio_is_private_and_retry_preserves_one_meeting(client, app, monkeypatch):
    register(client)
    response = upload_audio(client)
    meeting_id = response.json()["id"]
    owner_name = response.json()["original_filename"]
    client2 = TestClient(app)
    register(client2, "other@example.com", "Другой")
    assert client2.get(f"/api/meetings/{meeting_id}").status_code == 404
    assert client2.get(f"/api/meetings/{meeting_id}/source").status_code == 404
    # An already running operation is rejected instead of spawning a duplicate.
    db = app.state.session_factory()
    from app.models import Meeting
    meeting = db.get(Meeting, meeting_id)
    meeting.status = "transcribing"
    db.commit()
    db.close()
    assert client.post(f"/api/meetings/{meeting_id}/transcribe").status_code == 409
    assert client.get(f"/api/meetings/{meeting_id}").json()["original_filename"] == owner_name


def test_audio_transcription_failure_keeps_file_and_can_retry(client, app):
    register(client)
    provider = app.state.ai_provider
    original = provider.transcribe
    provider.transcribe = lambda path, duration: (_ for _ in ()).throw(RuntimeError("broken"))
    response = upload_audio(client)
    meeting_id = response.json()["id"]
    current = client.get(f"/api/meetings/{meeting_id}").json()
    assert current["status"] == "processing_error"
    from app.models import Meeting
    db = app.state.session_factory()
    stored_name = db.get(Meeting, meeting_id).stored_filename
    db.close()
    stored = Path(app.state.settings.storage_dir) / stored_name
    assert stored.is_file()
    provider.transcribe = original
    retry = client.post(f"/api/meetings/{meeting_id}/transcribe")
    assert retry.status_code == 202
    assert client.get(f"/api/meetings/{meeting_id}").json()["status"] == "transcription_ready"


def test_audio_text_can_be_edited_and_persisted(client):
    register(client)
    meeting_id = upload_audio(client).json()["id"]
    edited = "Изменённая расшифровка аудиозаписи встречи для проверки сохранения текста."
    response = client.patch(f"/api/meetings/{meeting_id}/text", json={"text": edited})
    assert response.status_code == 200
    assert client.get(f"/api/meetings/{meeting_id}").json()["edited_text"] == edited
