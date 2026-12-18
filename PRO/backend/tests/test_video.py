from __future__ import annotations

import shutil
import subprocess
import wave
from dataclasses import replace
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock

import pytest

from app.ai import AIProcessingError, StructuredResult, video_actions_with_evidence
from app.config import ROOT, get_settings
from app.main import create_app
from app.video import _run_media_tool, save_video_audio

from .conftest import FakeAI, register

VIDEO_UPLOAD = "/api/meetings/upload-video"
PLANNING_TRANSCRIPT = (
    "Обсудили доступность формы. Решили оставить текущий макет. "
    "Анна проверит форму до пятницы. Нужен ли отдельный тест?"
)
DISCUSSION_TRANSCRIPT = "Обсудили варианты макета и доступность формы. Потребуется ли отдельный тест?"


class OfflineVideoStub(FakeAI):
    """Scripted transcripts and results for the synthetic video fixtures."""

    def __init__(self, transcript=PLANNING_TRANSCRIPT, fail_stage=None):
        self.transcript = transcript
        self.fail_stage = fail_stage
        self.transcriptions = 0
        self.analyses = []

    def transcribe(self, audio_path, duration_seconds):
        self.transcriptions += 1
        with wave.open(str(audio_path)) as wav:
            assert wav.getframerate() == 16000 and wav.getnframes() > 0
        if self.fail_stage == "transcription":
            raise AIProcessingError("Тестовый сбой расшифровки")
        return self.transcript

    def analyze(self, text, meeting_type, context):
        self.analyses.append(text)
        if self.fail_stage == "analysis":
            raise AIProcessingError("Тестовый сбой анализа")
        assert text == self.transcript
        sentences = text.split(". ")
        result = StructuredResult(meeting_type=meeting_type, title="Проверка видео", summary=sentences[0])
        payload = result.model_dump()
        payload["warnings"] = ["Тестовый конспект на основе синтетической расшифровки"]
        payload["decisions"] = [sentence for sentence in sentences if sentence.startswith("Решили ")]
        payload["open_questions"] = [sentence for sentence in sentences if sentence.endswith("?")]
        for sentence in sentences:
            if " проверит форму до " in sentence:
                assignee, deadline = sentence.split(" проверит форму до ", 1)
                payload["action_items"].append({
                    "text": "Проверить форму", "assignee": assignee, "deadline": "до " + deadline.rstrip("."),
                    "status": "not_started", "source_fragment": sentence,
                })
        return payload


def create_offline_demo():
    directory = ROOT / "tmp" / "hw7-04-offline-demo"
    settings = replace(
        get_settings(), database_url="sqlite:///" + (directory / "demo.db").as_posix(),
        storage_dir=directory / "uploads",
    )
    return create_app(settings, ai_provider=OfflineVideoStub())


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("Тесты видео требуют FFmpeg и FFprobe")
    root = tmp_path_factory.mktemp("synthetic-video")
    for name, seconds, with_audio in (
        ("sample.mp4", 1, True), ("sample.webm", 1, True), ("silent.mp4", 1, False), ("long.mp4", 301, True),
    ):
        inputs = ["-f", "lavfi", "-i", "color=c=blue:s=32x32:r=1"]
        if with_audio:
            inputs += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000"]
        codecs = ["-c:v", "libvpx", "-c:a", "libopus"] if name.endswith(".webm") else ["-c:v", "mpeg4", "-c:a", "aac"]
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", *inputs, "-t", str(seconds), *codecs, str(root / name),
        ], check=True, timeout=30)
    return root


def test_video_uses_configured_paths_with_empty_path(settings, videos, monkeypatch):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    assert ffmpeg and ffprobe
    configured = replace(settings, ffprobe_command=ffprobe, ffmpeg_command=ffmpeg)
    configured.storage_dir.mkdir()
    run = Mock(wraps=_run_media_tool)
    monkeypatch.setattr("app.video._run_media_tool", run)
    monkeypatch.setenv("PATH", "")

    video = save_video_audio("sample.mp4", None, [(videos / "sample.mp4").read_bytes()], configured,
                             check_duplicate=lambda _: None)

    assert [call.args[0][0] for call in run.call_args_list] == [ffprobe, ffmpeg]
    with wave.open(str(configured.storage_dir / video.stored_name), "rb") as audio:
        assert audio.getframerate() == 16000 and audio.getnframes() > 0
    assert list(configured.storage_dir.iterdir()) == [configured.storage_dir / video.stored_name]


@pytest.mark.parametrize(("filename", "transcript", "has_task"), [
    ("sample.mp4", PLANNING_TRANSCRIPT, True), ("sample.webm", DISCUSSION_TRANSCRIPT, False),
])
def test_video_automatically_saves_audio_transcript_and_summary(client, settings, videos, filename, transcript, has_task):
    assert register(client).status_code == 201
    provider = OfflineVideoStub(transcript)
    client.app.state.ai_provider = provider
    with (videos / filename).open("rb") as source:
        response = client.post(VIDEO_UPLOAD, files={"file": (filename, source)}, data={
            "title": "Проверка видео", "meeting_date": "2026-12-14", "context_comment": "Синтетический тон",
        })
    assert response.status_code == 201, response.text
    meeting = response.json()
    assert meeting["source_type"] == "video"
    assert meeting["status"] == "transcribing"
    assert meeting["title"] == "Проверка видео"
    assert meeting["meeting_date"] == "2026-12-14"
    assert meeting["original_filename"] == filename
    assert meeting["audio_duration_seconds"] >= 1
    path = f"/api/meetings/{meeting['id']}"
    stored = client.get(path).json()
    assert stored["status"] == "result_ready"
    assert client.get("/api/meetings").json()[0]["status"] == "result_ready"
    assert stored["original_text"] == stored["edited_text"] == transcript
    result = stored["result"]
    assert result["summary"] and result["open_questions"]
    if has_task:
        assert result["decisions"] == ["Решили оставить текущий макет"]
        assert len(result["action_items"]) == 1
        task = result["action_items"][0]
        assert (task["assignee"], task["deadline"]) == ("Анна", "до пятницы")
        assert task["source_fragment"] in transcript
    else:
        assert result["decisions"] == result["action_items"] == []
    assert provider.transcriptions == 1 and provider.analyses == [transcript]

    response = client.get(f"{path}/source", params={"inline": True})
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "audio/wav"
    assert 'inline; filename="sample.wav"' == response.headers["Content-Disposition"]
    with wave.open(BytesIO(response.content)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        samples = wav.readframes(wav.getnframes())
        assert len(samples) == wav.getnframes() * 2 and any(samples)
    assert [file.suffix for file in settings.storage_dir.iterdir()] == [".wav"]
    assert register(client, "video-other@example.com").status_code == 201
    assert client.get(f"{path}/source").status_code == 404


@pytest.mark.parametrize(("fixture_name", "filename", "meeting_date"), [
    ("sample.mp4", "Планёрка + обзор (часть 1).MP4", "2026-12-08"),
    ("sample.webm", "Длинное-имя-" * 16 + "версия.webm", None),
])
def test_video_history_keeps_creation_metadata_after_edit_and_reanalysis(
    client, videos, fixture_name, filename, meeting_date,
):
    assert register(client).status_code == 201
    provider = OfflineVideoStub()
    client.app.state.ai_provider = provider
    fields = {"title": "Исходное название", "selected_type": "work_planning"}
    if meeting_date:
        fields["meeting_date"] = meeting_date
    with (videos / fixture_name).open("rb") as source:
        uploaded = client.post(VIDEO_UPLOAD, files={"file": (filename, source)}, data=fields)
    assert uploaded.status_code == 201, uploaded.text
    created = uploaded.json()
    created_at = created["created_at"]
    assert datetime.fromisoformat(created_at).utcoffset() == timedelta(0)
    path = f"/api/meetings/{created['id']}"
    first_row = client.get("/api/meetings").json()[0]
    assert first_row["title"] == "Исходное название"
    assert first_row["original_filename"] == filename
    assert first_row["created_at"] == created_at
    assert first_row["meeting_date"] == meeting_date
    assert first_row["status"] == "result_ready"

    draft = client.get(path).json()["result"]
    draft.update(title="Новое название", meeting_date=meeting_date)
    saved = client.put(f"{path}/result", json={"result": draft})
    assert saved.status_code == 200 and saved.json()["created_at"] == created_at
    assert client.get("/api/meetings").json()[0]["title"] == "Новое название"

    repeated = client.post(f"{path}/analyze", params={"confirm_replace": "true"})
    assert repeated.status_code == 202
    assert provider.transcriptions == 1 and len(provider.analyses) == 2
    refreshed = client.get("/api/meetings").json()[0]
    assert refreshed["title"] == "Новое название"
    assert refreshed["original_filename"] == filename
    assert refreshed["meeting_date"] == meeting_date
    assert refreshed["created_at"] == created_at
    assert refreshed["updated_at"] != first_row["updated_at"]
    assert refreshed["status"] == "result_ready"


@pytest.mark.parametrize("stage", ["transcription", "analysis"])
def test_video_retries_only_the_failed_stage_and_preserves_material(client, settings, videos, stage):
    assert register(client).status_code == 201
    provider = OfflineVideoStub(fail_stage=stage)
    client.app.state.ai_provider = provider
    with (videos / "sample.mp4").open("rb") as source:
        created = client.post(VIDEO_UPLOAD, files={"file": ("sample.mp4", source)})
    assert created.status_code == 201, created.text
    path = f"/api/meetings/{created.json()['id']}"
    failed = client.get(path).json()
    assert failed["status"] == stage + "_error"
    assert failed["error_message"] and failed["result"] is None
    raw_audio = client.get(f"{path}/source").content
    with wave.open(BytesIO(raw_audio)) as wav:
        assert wav.getnframes() > 0
    assert [file.suffix for file in settings.storage_dir.iterdir()] == [".wav"]

    provider.fail_stage = None
    if stage == "transcription":
        assert failed["edited_text"] == "" and provider.analyses == []
        assert client.post(f"{path}/analyze").status_code == 409
        assert client.post(f"{path}/transcribe").status_code == 202
        assert provider.transcriptions == 2 and provider.analyses == [PLANNING_TRANSCRIPT]
    else:
        assert failed["edited_text"] == failed["original_text"] == PLANNING_TRANSCRIPT
        assert client.post(f"{path}/transcribe").status_code == 409
        assert client.post(f"{path}/analyze").status_code == 202
        assert provider.transcriptions == 1 and provider.analyses == [PLANNING_TRANSCRIPT, PLANNING_TRANSCRIPT]

    recovered = client.get(path).json()
    assert recovered["status"] == "result_ready" and recovered["error_message"] is None
    assert recovered["edited_text"] == PLANNING_TRANSCRIPT
    assert client.get(f"{path}/source").content == raw_audio


def test_video_without_a_stub_never_builds_a_network_provider(client, videos, monkeypatch):
    assert register(client).status_code == 201
    client.app.state.ai_provider = None
    build_provider = Mock()
    monkeypatch.setattr("app.main.build_provider", build_provider)
    with (videos / "sample.webm").open("rb") as source:
        response = client.post(VIDEO_UPLOAD, files={"file": ("sample.webm", source)})
    assert response.status_code == 201, response.text
    meeting = client.get(f"/api/meetings/{response.json()['id']}").json()
    assert meeting["status"] == "transcription_error"
    assert "офлайн-заглушку" in meeting["error_message"]
    build_provider.assert_not_called()


def test_video_discards_unverified_tasks_and_metadata():
    actions = video_actions_with_evidence(PLANNING_TRANSCRIPT, [
        {"text": "Проверить форму", "source_fragment": "Анна проверит форму до пятницы", "assignee": "Анна", "deadline": "в четверг"},
        {"text": "Удалить макет", "source_fragment": "Сергей удалит макет", "assignee": "Сергей"},
    ])
    assert len(actions) == 1
    assert actions[0]["assignee"] == "Анна" and actions[0]["deadline"] == "Не указан"
    assert actions[0]["needs_review"] is True


@pytest.mark.parametrize(("filename", "code", "message"), [
    ("broken.mp4", 422, "Не удалось прочитать видео"),
    ("silent.mp4", 422, "нет звуковой дорожки"),
    ("long.mp4", 413, "300 секунд"),
    ("different.webm", 422, "не соответствует расширению"),
])
def test_video_rejects_invalid_media_and_cleans_temporary_files(client, settings, videos, filename, code, message):
    assert register(client).status_code == 201
    fixture = "sample.mp4" if filename in {"broken.mp4", "different.webm"} else filename
    data = (videos / fixture).read_bytes()
    if filename == "broken.mp4":
        data = data[:32]
    response = client.post(VIDEO_UPLOAD, files={"file": (filename, data)})
    assert response.status_code == code, response.text
    assert message in response.json()["detail"]
    assert list(settings.storage_dir.iterdir()) == []
    assert client.get("/api/meetings").json() == []


def test_video_enforces_size_and_file_count_before_processing(client, settings):
    assert client.post(VIDEO_UPLOAD, files={"file": ("test.mp4", b"data")}).status_code == 401
    assert register(client).status_code == 201
    object.__setattr__(settings, "max_video_bytes", 16)
    response = client.post(VIDEO_UPLOAD, files={"file": ("large.mp4", b"X" * 17)})
    assert response.status_code == 413
    assert "лимит" in response.json()["detail"]
    duplicate = [("file", ("one.mp4", b"data")), ("file", ("two.webm", b"data"))]
    response = client.post(VIDEO_UPLOAD, files=duplicate)
    assert response.status_code == 422
    assert response.json()["detail"] == "Выберите один видеофайл"
    assert client.post(VIDEO_UPLOAD, files={"file": ("test.mov", b"data")}).status_code == 415
    assert client.post(VIDEO_UPLOAD, files={"file": ("empty.mp4", b"")}).status_code == 400
    assert list(settings.storage_dir.iterdir()) == []
