from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4
import json
import os
import wave

import pytest
from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text as sql_text
from sqlalchemy.engine import URL

from app.cloud import CloudRuntime
from app.demo_budget import (
    DETECT, SUMMARY, TRANSCRIBE, VIDEO_PLAN, DemoBudget, DemoDenied, DemoQuota,
    DemoUploadGrant, active_operation, plan_total,
)
from app.main import create_app
from app.models import CloudJob, utcnow

from .conftest import register
from .test_cloud import FilesystemBlob
from .test_video import videos
from .test_yandex_disk import PUBLIC_URL, disk_file, mock_disk


TRANSCRIPT = "На встрече согласовали проверить карточку заявки. Редактор готовит текст к пятнице."


class MockOpenAI:
    def __init__(self, transcript=TRANSCRIPT):
        self.transcript = transcript
        self.calls = []
        self.failure = None
        self.languages = [{"code": "ru"}]
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(
            with_raw_response=SimpleNamespace(create=self.transcribe)))
        self.responses = SimpleNamespace(with_raw_response=SimpleNamespace(create=self.text))

    def transcribe(self, **options):
        self.calls.append(TRANSCRIBE)
        assert options["model"] == "gpt-transcribe"
        assert options["file"][2] == "audio/wav"
        if self.failure == TRANSCRIBE:
            raise TimeoutError
        return SimpleNamespace(headers={"x-request-id": "test"}, http_response=SimpleNamespace(
            json=lambda: {"text": self.transcript, "languages": self.languages, "usage": {"seconds": 1}}))

    def text(self, **options):
        stage = SUMMARY if options["max_output_tokens"] == 2048 else DETECT
        self.calls.append(stage)
        assert options["model"] == "gpt-6.1-terra"
        assert options["service_tier"] == "default" and options["truncation"] == "disabled"
        assert options["store"] is False and not options.get("tools")
        if self.failure == stage:
            raise TimeoutError
        payload = {"meeting_type": "work_planning", "confidence": "high", "explanation": "Рабочие задачи"}
        if stage == SUMMARY:
            payload |= {"title": "Проверка карточки", "summary": "Участники обсудили карточку заявки.",
                        "decisions": ["Проверить карточку заявки."],
                        "action_items": [{"text": "Подготовить текст", "assignee": "Редактор",
                                          "deadline": "к пятнице", "source_fragment": "Редактор готовит текст к пятнице."}],
                        "open_questions": []}
        return SimpleNamespace(headers={"x-request-id": "test"}, parse=lambda: SimpleNamespace(
            usage=SimpleNamespace(input_tokens=300, output_tokens=100,
                                  input_tokens_details=SimpleNamespace(cached_tokens=0, cache_write_tokens=0)),
            status="completed", output_text=json.dumps(payload), model="gpt-6.1-terra", service_tier="default"))


@pytest.fixture
def demo(settings, tmp_path):
    settings = replace(settings, public_demo=True, max_audio_duration_seconds=300,
                       max_document_bytes=2_000_000)
    postgres_port = os.getenv("HW7_DEMO_TEST_PG_PORT")
    if postgres_port:
        # An opt-in local integration run. No DSN or external host is accepted.
        isolated = URL.create("postgresql+psycopg", username="hw7_test", host="127.0.0.1",
                              port=int(postgres_port), database="hw7_demo")
        schema = f"test_{uuid4().hex}"
        engine = create_engine(isolated)
        with engine.begin() as connection:
            connection.execute(sql_text(f"CREATE SCHEMA {schema}"))
        engine.dispose()
        settings = replace(settings, database_url=isolated.set(query={"options": f"-csearch_path={schema}"}))
    messages = []
    transport = MockOpenAI()
    media = FilesystemBlob(tmp_path / "private")
    cloud = CloudRuntime(media, messages.append, prefix="hw7-demo")
    app = create_app(settings, cloud=cloud, demo_client=transport)
    with app.state.session_factory.begin() as db:
        db.add(DemoQuota(id=1, enabled=True, unit_limit=10, money_limit=500000,
                         units_used=0, units_held=0, spent=0, held=0))
    return app, transport, media, messages


def run(cloud, app, job_id):
    for _ in range(6):
        if cloud.consume(app, job_id):
            return
    pytest.fail("Job did not complete")


def local_upload(demo, client, name, kind, data, **extras):
    app, _, media, _ = demo
    result = client.post("/api/cloud/uploads", json={"name": name, "size": len(data), "kind": kind, **extras})
    assert result.status_code == 201, result.text
    job = result.json()
    media.write(job["pathname"], data)
    with app.state.session_factory.begin() as db:
        db.get(CloudJob, job["id"]).state = "queued"
    run(app.state.cloud, app, job["id"])
    return client.get(f'/api/cloud/jobs/{job["id"]}').json()


def test_aborted_upload_visible_and_retry_preserves_global_limit(demo):
    app, ai, media, messages = demo
    with TestClient(app) as owner, TestClient(app) as other:
        assert register(owner).status_code == 201
        assert register(other, email="other@example.com").status_code == 201
        payload = {"name": "recording.mp4", "kind": "video", "size": 1000}
        first = owner.post("/api/cloud/uploads", json=payload).json()
        grant = first["id"]
        route = f"/api/cloud/uploads/{grant}/cancel"
        assert owner.get("/api/cloud/jobs").json()[0]["state"] == "awaiting_upload"
        assert other.get("/api/cloud/jobs").json() == []
        assert other.post(route).status_code == 404
        with app.state.session_factory.begin() as db:
            row = db.get(CloudJob, grant)
            db.add(DemoUploadGrant(job_id=grant, expires_at=row.expires_at))
        assert owner.post(route).json()["error_status"] == 499
        assert owner.post(route).json()["error_status"] == 499
        assert app.state.cloud.consume(app, grant)
        media.write(first["pathname"], b"late blob")
        retry = owner.post("/api/cloud/uploads", json=payload)
        assert retry.status_code == 201
        assert other.post("/api/cloud/uploads", json=payload).status_code == 429
        second = retry.json()["id"]
        with app.state.session_factory.begin() as db:
            db.get(DemoUploadGrant, grant).expires_at = utcnow() - timedelta(seconds=1)
            db.get(CloudJob, second).state = "queued"
        assert owner.post(f"/api/cloud/uploads/{second}/cancel").status_code == 409
        assert other.post("/api/cloud/uploads", json=payload).status_code == 201
        with app.state.session_factory() as db:
            assert db.get(CloudJob, grant).cleaned_at is not None
        assert not (media.root / first["pathname"]).exists()
        assert not ai.calls and not messages
        assert owner.get("/api/demo").json()["remaining"] == 10


def test_expiry_visible_and_cancelling_before_token_frees_slot(demo):
    app, ai, _, messages = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        payload = {"name": "recording.webm", "kind": "video", "size": 1000}
        job_id = client.post("/api/cloud/uploads", json=payload).json()["id"]
        assert client.post(f"/api/cloud/uploads/{job_id}/cancel").json()["error_status"] == 499
        pending = client.post("/api/cloud/uploads", json=payload)
        assert pending.status_code == 201
        pending_id = pending.json()["id"]
        with app.state.session_factory.begin() as db:
            db.get(CloudJob, pending_id).expires_at = utcnow() - timedelta(seconds=1)
        result = client.get("/api/cloud/jobs")
        expired = next(job for job in result.json() if job["id"] == pending_id)
        assert expired["state"] == "failed" and expired["error_status"] == 410
        assert not ai.calls and not messages


def test_completed_input_is_retained_until_token_deadline(demo):
    app, _, media, _ = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        post = client.post("/api/cloud/uploads", json={"name": "sample.webm", "kind": "video", "size": 1000}).json()
        media.write(post["pathname"], b"token-bound blob")
        with app.state.session_factory.begin() as db:
            job = db.get(CloudJob, post["id"])
            job.state = "done"
            db.add(DemoUploadGrant(job_id=job.id, expires_at=job.expires_at))
        assert app.state.cloud.consume(app, post["id"])
        assert (media.root / post["pathname"]).exists()
        with app.state.session_factory.begin() as db:
            db.get(DemoUploadGrant, post["id"]).expires_at = utcnow() - timedelta(seconds=1)
        assert client.post("/api/cloud/uploads", json={"name": "next.webm", "kind": "video", "size": 1000}).status_code == 201
        assert not (media.root / post["pathname"]).exists()


def test_parallel_global_limits_and_restart(demo):
    app, _, _, _ = demo
    barrier = Barrier(14)

    def contender(_):
        budget = DemoBudget(app.state.session_factory)
        operation = str(uuid4())
        barrier.wait(timeout=20)
        try:
            budget.reserve(operation, VIDEO_PLAN)
        except DemoDenied as error:
            assert error.status == 429
            return False
        scope = active_operation.set(operation)
        try:
            assert plan_total(VIDEO_PLAN) == 49020
            for stage, amount in zip(VIDEO_PLAN, (22500, 5030, 21490), strict=True):
                budget.start(stage)
                budget.settle(stage, amount)
        finally:
            active_operation.reset(scope)
        budget.close(operation)
        return True

    with ThreadPoolExecutor(14) as pool:
        assert sum(pool.map(contender, range(14))) == 10
    rebooted = create_app(app.state.settings, cloud=app.state.cloud, demo_client=MockOpenAI())
    with TestClient(rebooted) as client:
        assert register(client).status_code == 201
        assert client.get("/api/demo").json() == {"limit": 10, "remaining": 0, "status": "exhausted"}
    state = rebooted.state.demo.snapshot()
    assert state["spent"] == 490200 and state["reserved"] == 0 and state["used"] == 10


def test_concurrent_http_detection_cannot_exceed_the_global_limit(demo):
    app, transport, _, _ = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        ids = [client.post("/api/meetings", json={"text": TRANSCRIPT}).json()["id"] for _ in range(12)]
        gate = Barrier(len(ids))

        def detect(meeting_id):
            gate.wait(timeout=20)
            return client.post(f"/api/meetings/{meeting_id}/detect-type").status_code

        with ThreadPoolExecutor(len(ids)) as pool:
            codes = list(pool.map(detect, ids))
        assert sorted(codes) == [200] * 10 + [429] * 2
        assert transport.calls == [DETECT] * 10
        assert client.get("/api/demo").json() == {"limit": 10, "remaining": 0, "status": "exhausted"}


def test_financial_hold_is_hard_and_ambiguous_request_never_replays(demo):
    app, _, _, _ = demo
    budget = app.state.demo
    budget.admin("set", "Изолированная проверка", units=10, money=50000)
    operation = str(uuid4())
    budget.reserve(operation, VIDEO_PLAN)
    with pytest.raises(DemoDenied, match="исчерпан"):
        budget.reserve(str(uuid4()), (DETECT,))
    scope = active_operation.set(operation)
    try:
        budget.start(TRANSCRIBE)
        budget.settle(TRANSCRIBE, None, "uncertain")
        with pytest.raises(DemoDenied, match="повтор"):
            budget.start(TRANSCRIBE)
        with pytest.raises(DemoDenied):
            budget.start(SUMMARY)
    finally:
        active_operation.reset(scope)
    budget.close(operation)
    state = budget.snapshot()
    assert state["reserved"] == 22500 and state["unknown"] == 1 and state["used"] == 1
    budget.admin("reconcile", "Подтверждение тестовой квитанции", operation=operation, stage=TRANSCRIBE, actual=75)
    assert budget.snapshot()["spent"] == 75


def test_protected_transports_and_data_remain_available_after_pause(demo, videos, mock_disk):
    app, transport, media, messages = demo
    source = (videos / "sample.mp4").read_bytes()
    mock_disk(disk_file("sample.mp4", source))
    with TestClient(app) as first, TestClient(app) as second:
        assert register(first).status_code == 201
        assert second.post("/api/auth/register", json={
            "email": "other@example.com", "name": "Другой тестовый пользователь",
            "password": "other-test-password", "password_repeat": "other-test-password",
        }).status_code == 201
        response = first.post("/api/cloud/import-video", json={"url": PUBLIC_URL})
        assert response.status_code == 202, response.text
        job_id, = messages
        assert not app.state.cloud.consume(app, job_id)
        status = first.get(f"/api/cloud/jobs/{job_id}").json()
        meeting = status["meeting_id"]
        assert first.get(f"/api/meetings/{meeting}").json()["status"] == "transcribing"
        assert not app.state.cloud.consume(app, job_id)
        assert first.get(f"/api/meetings/{meeting}").json()["status"] == "analyzing"
        run(app.state.cloud, app, job_id)
        assert transport.calls == [TRANSCRIBE, DETECT, SUMMARY]
        result = first.get(f"/api/meetings/{meeting}").json()["result"]
        assert result["decisions"] and result["action_items"][0]["assignee"] == "Редактор"
        for suffix in ("", "/source", "/export", "/transcribe", "/detect-type", "/analyze"):
            method = second.post if suffix in {"/transcribe", "/detect-type", "/analyze"} else second.get
            assert method(f"/api/meetings/{meeting}{suffix}").status_code == 404
        assert second.get(f"/api/cloud/jobs/{job_id}").status_code == 404
        assert second.get("/api/meetings").json() == []
        duplicate = local_upload(demo, first, "same.mp4", "video", source)
        assert duplicate["error_status"] == 409
        assert transport.calls == [TRANSCRIBE, DETECT, SUMMARY]
        assert not list((media.root / "hw7-demo" / "in").glob("*"))
        app.state.demo.admin("set", "Финансовое исчерпание для теста", units=10, money=1700)
        assert first.get("/api/demo").json()["status"] == "exhausted"
        assert first.post(f"/api/meetings/{meeting}/analyze?confirm_replace=true").status_code == 429
        assert first.post("/api/cloud/import-video", json={"url": PUBLIC_URL}).status_code == 429
        assert first.get("/api/meetings").status_code == 200
        assert first.get(f"/api/meetings/{meeting}/source").content.startswith(b"RIFF")
        result["summary"] = "Уточнено владельцем."
        assert first.put(f"/api/meetings/{meeting}/result", json={"result": result}).status_code == 200
        for output in ("pdf", "docx"):
            assert first.get(f"/api/meetings/{meeting}/export?format={output}").status_code == 200
    assert len(transport.calls) == 3


def test_audio_silence_does_not_request_text_and_unknown_does_not_retry(demo, videos):
    app, transport, _, _ = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        transport.transcript = "Длинный фрагмент с ошибочно распознанным текстом"
        transport.languages = []
        job = local_upload(demo, client, "music.webm", "video", (videos / "sample.webm").read_bytes())
        assert client.get(f'/api/meetings/{job["meeting_id"]}').json()["result"] is None
        assert transport.calls == [TRANSCRIBE]
        transport.transcript = TRANSCRIPT
        transport.languages = [{"code": "ru"}]
        transport.failure = TRANSCRIBE
        job = local_upload(demo, client, "speech.mp4", "video", (videos / "sample.mp4").read_bytes())
        for _ in range(3):
            run(app.state.cloud, app, job["id"])
        assert transport.calls == [TRANSCRIBE, TRANSCRIBE]
        assert app.state.demo.snapshot()["unknown"] == 1


def test_text_document_and_reanalysis_share_budget(demo):
    app, transport, _, messages = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        assert client.post("/api/meetings", json={"text": "с" * 8000}).status_code == 422
        assert client.post("/api/meetings/upload-video").status_code == 404
        assert client.post("/api/cloud/import-video", json={"url": "https://example.org/not-a-share"}).status_code == 422
        text = client.post("/api/meetings", json={"text": TRANSCRIPT}).json()
        document = local_upload(demo, client, "notes.txt", "document", TRANSCRIPT.encode())["meeting_id"]
        for meeting in (text["id"], document):
            assert client.post(f"/api/meetings/{meeting}/detect-type").status_code == 200
            assert client.post(f"/api/meetings/{meeting}/analyze").status_code == 202
            run(app.state.cloud, app, messages[-1])
        assert client.post(f'/api/meetings/{text["id"]}/analyze?confirm_replace=true').status_code == 202
        run(app.state.cloud, app, messages[-1])
        assert transport.calls == [DETECT, SUMMARY, DETECT, SUMMARY, SUMMARY]
        assert app.state.demo.snapshot()["used"] == 5
        with app.state.session_factory.begin() as db:
            db.delete(db.get(DemoQuota, 1))
        assert client.post(f"/api/meetings/{document}/detect-type").status_code == 503
        assert client.post(f"/api/meetings/{document}/analyze?confirm_replace=true").status_code == 503
        assert len(transport.calls) == 5


def test_docx_is_parsed_offline_under_public_limits(demo):
    app, transport, _, _ = demo
    source = BytesIO()
    document = Document()
    document.add_paragraph(TRANSCRIPT)
    document.save(source)
    with TestClient(app) as client:
        assert register(client).status_code == 201
        job = local_upload(demo, client, "training.docx", "document", source.getvalue())
        assert job["state"] == "done"
        assert client.get(f'/api/meetings/{job["meeting_id"]}').json()["original_text"] == TRANSCRIPT
    assert not transport.calls and app.state.demo.snapshot()["reserved"] == 0


def test_automatic_text_reserves_both_stages_and_preserves_results_if_rerun_fails(demo):
    app, transport, _, messages = demo
    with TestClient(app) as client:
        assert register(client).status_code == 201
        meeting_id = client.post("/api/meetings", json={"text": TRANSCRIPT, "title": "План <проверка> & правки"}).json()["id"]
        path = f"/api/meetings/{meeting_id}"
        budget = app.state.demo
        budget.admin("set", "Проверка полного резерва", units=10, money=25000)
        assert client.post(path + "/analyze").status_code == 429
        assert not messages and not transport.calls
        budget.admin("set", "Восстановление параметров теста", units=10, money=500000)
        assert client.post(path + "/analyze").status_code == 202
        assert client.post(path + "/analyze").status_code == 409
        run(app.state.cloud, app, messages[-1])
        assert transport.calls == [DETECT, SUMMARY] and budget.snapshot()["used"] == 1
        result = client.get(path).json()["result"]
        result["title"] = "План <проверка> & правки"
        assert client.put(path + "/result", json={"result": result}).status_code == 200
        transport.failure = SUMMARY
        assert client.post(path + "/analyze?confirm_replace=true").status_code == 202
        assert client.put(path + "/result", json={"result": result}).status_code == 409
        run(app.state.cloud, app, messages[-1])
        state = client.get(path).json()
        assert state["status"] == "result_ready" and state["result"]["title"] == result["title"] and state["error_message"]
        assert client.get(path + "/export").content.startswith(b"%PDF")
        assert client.patch(path + "/text", json={"text": TRANSCRIPT + " Уточнено."}).status_code == 200
        budget.admin("pause", "Проверка редактирования при остановленном AI")
        assert client.put(path + "/result", json={"result": result}).status_code == 200
        assert client.get(path + "/export").content.startswith(b"%PDF")


def test_audio_limit_cleanup_and_retry_use_the_shared_budget(demo):
    app, transport, media, messages = demo

    def recording(seconds):
        result = BytesIO()
        with wave.open(result, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\0" * int(seconds * 16000))
        return result.getvalue()

    with TestClient(app) as client:
        assert register(client).status_code == 201
        pending = client.post("/api/cloud/uploads", json={"name": "abandoned.wav", "size": 12, "kind": "audio"}).json()
        media.write(pending["pathname"], b"abandoned")
        with app.state.session_factory.begin() as db:
            db.get(CloudJob, pending["id"]).expires_at = utcnow() - timedelta(seconds=1)
        too_long = local_upload(demo, client, "limit.wav", "audio", recording(300.2))
        assert too_long["error_status"] == 413
        assert not transport.calls and app.state.demo.snapshot()["used"] == 0
        assert not (media.root / pending["pathname"]).exists()
        normal = local_upload(demo, client, "training.wav", "audio", recording(1))
        meeting_id = normal["meeting_id"]
        path = f"/api/meetings/{meeting_id}"
        assert client.get(path).json()["status"] == "transcription_ready"
        assert client.post(path + "/transcribe").status_code == 202
        run(app.state.cloud, app, messages[-1])
        assert transport.calls == [TRANSCRIBE, TRANSCRIBE] and app.state.demo.snapshot()["used"] == 2
