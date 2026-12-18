from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from threading import Event
from unittest.mock import Mock
import wave

from fastapi.testclient import TestClient

from app.cloud import CloudRuntime, download_public_video
from app.main import create_app
from app.models import CloudJob
from app.video import _extract_audio

from .conftest import FakeAI, register
from .test_video import OfflineVideoStub, videos
from .test_yandex_disk import PUBLIC_URL, STORAGE_REDIRECT_URL, disk_file, mock_disk


class FilesystemBlob:
    def __init__(self, root):
        self.root = root

    @contextmanager
    def local_file(self, name):
        file = self.root / name
        if not file.is_file():
            raise FileNotFoundError(name)
        yield file

    def put(self, name, path, _media_type):
        self.write(name, path.read_bytes())

    def write(self, name, data):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def discard(self, name):
        (self.root / name).unlink(missing_ok=True)


def login(client):
    assert client.post("/api/auth/login", json={"email": "anna@example.com", "password": "password123"}).status_code == 200


def test_cloud_import_exposes_each_committed_stage(settings, tmp_path, videos, mock_disk, monkeypatch):
    entered = {stage: Event() for stage in ("download", "transcribing", "analyzing")}
    release = {stage: Event() for stage in entered}

    def hold(stage):
        entered[stage].set()
        assert release[stage].wait(timeout=15)

    def download(*args):
        hold("download")
        return download_public_video(*args)

    class StagedAI(OfflineVideoStub):
        def transcribe(self, *args):
            hold("transcribing")
            return super().transcribe(*args)

        def analyze(self, *args):
            hold("analyzing")
            return super().analyze(*args)

    monkeypatch.setattr("app.cloud.download_public_video", download)
    mock_disk(disk_file("sample.mp4", (videos / "sample.mp4").read_bytes()))
    messages = []
    cloud = CloudRuntime(FilesystemBlob(tmp_path / "blob"), messages.append)
    app = create_app(settings, StagedAI(), cloud=cloud)

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        assert register(client).status_code == 201
        response = client.post("/api/cloud/import-video", json={"url": PUBLIC_URL, "selected_type": "work_planning"})
        assert response.status_code == 202
        pending = response.json()
        assert pending["state"] == "queued" and pending["accepted"]
        job_id, = messages
        job_url = f"/api/cloud/jobs/{job_id}"
        worker = executor.submit(cloud.consume, app, job_id)
        try:
            assert entered["download"].wait(timeout=15)
            job = client.get(job_url).json()
            assert job["state"] == "running" and job["meeting_id"] is None
            assert client.get("/api/cloud/jobs").json() == [job]
            release["download"].set()

            assert entered["transcribing"].wait(timeout=15)
            meeting_id = client.get(job_url).json()["meeting_id"]
            assert meeting_id is not None
            meeting_url = f"/api/meetings/{meeting_id}"
            assert client.get(meeting_url).json()["status"] == "transcribing"
            assert client.get("/api/cloud/jobs").json() == []
            assert client.get("/api/meetings").json()[0]["status"] == "transcribing"
            release["transcribing"].set()

            assert entered["analyzing"].wait(timeout=15)
            meeting = client.get(meeting_url).json()
            assert meeting["status"] == "analyzing" and meeting["original_text"]
            assert client.get("/api/meetings").json()[0]["status"] == "analyzing"
        finally:
            for event in release.values():
                event.set()
        assert worker.result(timeout=15)
        assert client.get(job_url).json()["state"] == "done"
        assert client.get(meeting_url).json()["status"] == "result_ready"


def test_cloud_worker_finishes_without_browser_and_deduplicates_across_sources(settings, tmp_path, videos, mock_disk, monkeypatch):
    media = FilesystemBlob(tmp_path / "blob")
    consumer_messages = []
    cloud = CloudRuntime(media, consumer_messages.append)
    provider = OfflineVideoStub()
    app = create_app(settings, provider, cloud=cloud)
    extract = Mock(wraps=_extract_audio)
    monkeypatch.setattr("app.video._extract_audio", extract)
    webm = (videos / "sample.webm").read_bytes()
    requests = mock_disk(disk_file("sample.webm", webm, redirect_url=STORAGE_REDIRECT_URL))

    with TestClient(app) as client:
        assert client.post("/api/cloud/import-video", json={"url": PUBLIC_URL}).status_code == 401
        assert register(client).status_code == 201
        assert client.get("/api/video/processing-mode").json() == {"mode": "offline", "upload": "blob"}
        assert client.post("/api/meetings/import-video", json={"url": PUBLIC_URL}).status_code == 404
        imported = client.post("/api/cloud/import-video", json={"url": PUBLIC_URL, "meeting_date": "2026-12-16"})
        assert imported.status_code == 202
        pending = imported.json()
        assert pending["accepted"] and pending["origin"] == "yandex_disk" and not pending["meeting_id"]
        assert client.get("/api/cloud/jobs").json() == [pending]
        assert provider.transcriptions == 0 and not requests

    # Both HTTP client and original API instance are gone. The worker sees only the durable job ID.
    worker = CloudRuntime(FilesystemBlob(media.root), consumer_messages.append)
    worker_app = create_app(settings, provider, cloud=worker, initialize=False)
    job_id, = consumer_messages
    assert worker.consume(worker_app, job_id)
    assert worker.consume(worker_app, job_id)
    assert provider.transcriptions == len(provider.analyses) == extract.call_count == 1

    with TestClient(worker_app) as client:
        login(client)
        [original] = client.get("/api/meetings").json()
        assert original["status"] == "result_ready" and original["source_origin"] == "yandex_disk"
        assert datetime.fromisoformat(original["created_at"]) == datetime.fromisoformat(pending["created_at"])
        assert original["meeting_date"] == "2026-12-16"
        assert original["original_filename"] == "sample.webm"
        source = client.get(f"/api/meetings/{original['id']}/source?inline=true", headers={"Range": "bytes=0-3"})
        assert source.status_code == 206 and source.content == b"RIFF"
        repeated = client.post("/api/cloud/import-video", json={"url": PUBLIC_URL}).json()
        assert worker.consume(worker_app, repeated["id"])
        assert client.get(f"/api/cloud/jobs/{repeated['id']}").json()["error_status"] == 409
        uploaded = client.post("/api/cloud/uploads", json={"name": "copied.webm", "size": len(webm), "kind": "video"}).json()
        media.write(uploaded["pathname"], webm)
        with worker_app.state.session_factory() as db:
            # The verified completion callback changes the row before publishing.
            db.get(CloudJob, uploaded["id"]).state = "queued"
            db.commit()
        assert worker.consume(worker_app, uploaded["id"])
        assert client.get(f"/api/cloud/jobs/{uploaded['id']}").json()["error_status"] == 409
        assert not (media.root / uploaded["pathname"]).exists()
        assert len(client.get("/api/meetings").json()) == 1

        mp4 = (videos / "sample.mp4").read_bytes()
        direct = client.post("/api/cloud/uploads", json={"name": "sample.mp4", "size": len(mp4), "kind": "video"}).json()
        media.write(direct["pathname"], mp4)
        with worker_app.state.session_factory() as db:
            db.get(CloudJob, direct["id"]).state = "queued"
            db.commit()
        assert worker.consume(worker_app, direct["id"])
        rows = client.get("/api/meetings").json()
        assert len(rows) == 2
        assert {row["source_origin"] for row in rows} == {"local_file", "yandex_disk"}

        assert register(client, "other@example.com").status_code == 201
        assert client.get(f"/api/cloud/jobs/{job_id}").status_code == 404
        assert client.get(f"/api/meetings/{original['id']}/source").status_code == 404
    assert provider.transcriptions == len(provider.analyses) == extract.call_count == 2


def test_cloud_preserves_lite_materials_exports_and_reconciles_pending_queue(settings, tmp_path):
    media = FilesystemBlob(tmp_path / "blob")
    messages = []
    publish = Mock(side_effect=[OSError("queue unavailable"), None])
    cloud = CloudRuntime(media, publish)
    app = create_app(settings, FakeAI(), cloud=cloud)
    with TestClient(app) as client:
        assert register(client).status_code == 201
        created = client.post("/api/meetings", json={"text": "Длинный тестовый материал для облачной проверки.",
                                                    "selected_type": "work_planning"}).json()
        meeting_id = created["id"]
        route = f"/api/meetings/{meeting_id}"
        assert client.post(route + "/analyze").status_code == 202
        assert client.get(route).json()["status"] == "analyzing"
        assert publish.call_count == 2
        work = publish.call_args[0][0]
        assert cloud.consume(app, work)
        assert cloud.consume(app, work)
        assert client.get(route).json()["result_version"] == 1
        assert client.get(route + "/export?format=pdf").content.startswith(b"%PDF")
        assert client.get(route + "/export?format=docx").content.startswith(b"PK")

        cloud.send = messages.append
        buffer = BytesIO()
        with wave.open(buffer, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\0\0" * 16000)
        for kind, filename, content in (
            ("document", "document.txt", "В документе есть достаточно текста для обработки.".encode()),
            ("audio", "audio.wav", buffer.getvalue()),
        ):
            reservation = client.post("/api/cloud/uploads", json={"name": filename, "size": len(content), "kind": kind}).json()
            media.write(reservation["pathname"], content)
            with app.state.session_factory() as db:
                db.get(CloudJob, reservation["id"]).state = "queued"
                db.commit()
            assert client.get(f"/api/cloud/jobs/{reservation['id']}").json()["accepted"]
            assert cloud.consume(app, messages[-1])
            item = client.get(f"/api/cloud/jobs/{reservation['id']}").json()
            assert item["state"] == "done"
            detail = client.get(f"/api/meetings/{item['meeting_id']}").json()
            assert detail["source_type"] == kind and detail["source_origin"] == "local_file"
            assert detail["status"] == ("transcription_ready" if kind == "audio" else "material_uploaded")
            downloaded = client.get(f"/api/meetings/{detail['id']}/source")
            assert downloaded.content == content
            assert not (media.root / reservation["pathname"]).exists()
