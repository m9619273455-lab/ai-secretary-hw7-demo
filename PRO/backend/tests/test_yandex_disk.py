from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock

import httpx2
import pytest

from app.main import create_app
from app.video import _extract_audio
from fastapi.testclient import TestClient

from .conftest import register
from .test_video import OfflineVideoStub, VIDEO_UPLOAD, videos


IMPORT = "/api/meetings/import-video"
PUBLIC_URL = "https://disk.yandex.ru/d/SyntheticTestFile"
DOWNLOAD_URL = "https://downloader.disk.yandex.ru/disk/test-file"
REDIRECT_URL = "https://downloader.disk.yandex.net/disk/test-file"
STORAGE_REDIRECT_URL = "https://mds.storage.yandex.net/disk/test-file"


@pytest.fixture
def mock_disk(monkeypatch):
    calls = []

    def install(handler):
        def intercept(request):
            assert request.method == "GET"
            assert "authorization" not in request.headers
            calls.append(request.url)
            return handler(request)

        def client(**options):
            assert not options["trust_env"] and not options["follow_redirects"]
            return httpx2.Client(transport=httpx2.MockTransport(intercept), **options)

        monkeypatch.setattr("app.yandex_disk.Client", client)
        return calls

    return install


def payload(body: bytes, **headers):
    return httpx2.Response(200, headers=headers, stream=httpx2.ByteStream(body))


def disk_file(filename, data, download=None, redirect_url=None, declared_size=None):
    def handler(request):
        if request.url.host == "cloud-api.yandex.net":
            assert request.url.params["public_key"] == PUBLIC_URL
            if request.url.path.endswith("/download"):
                return httpx2.Response(200, json={"href": DOWNLOAD_URL, "method": "GET", "templated": False})
            assert request.url.path == "/v1/disk/public/resources"
            size = len(data) if declared_size is None else declared_size
            return httpx2.Response(200, json={"type": "file", "name": filename, "size": size})
        if download is not None:
            return download(request)
        if redirect_url and str(request.url) == DOWNLOAD_URL:
            return httpx2.Response(302, headers={"Location": redirect_url})
        assert str(request.url) == (redirect_url or DOWNLOAD_URL)
        return payload(data, **{"Content-Length": str(len(data))})

    return handler


@pytest.mark.parametrize(("filename", "redirect_url", "redirect_host"), [
    ("sample.mp4", STORAGE_REDIRECT_URL, "mds.storage.yandex.net"),
    ("sample.webm", REDIRECT_URL, "downloader.disk.yandex.net"),
])
def test_import_runs_the_same_video_pipeline_and_deduplicates_upload(
    client, settings, videos, mock_disk, filename, redirect_url, redirect_host, monkeypatch
):
    extract = Mock(wraps=_extract_audio)
    monkeypatch.setattr("app.video._extract_audio", extract)
    provider = OfflineVideoStub()
    client.app.state.ai_provider = provider
    assert register(client).status_code == 201
    binary = (videos / filename).read_bytes()
    requests = mock_disk(disk_file(filename, binary, redirect_url=redirect_url))
    created = client.post(IMPORT, json={"url": PUBLIC_URL + "?share=1#fragment", "title": "Облачная встреча",
                                       "meeting_date": "2026-12-16", "selected_type": "work_planning"})
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "transcribing"
    source_id = created.json()["id"]
    saved = client.get(f"/api/meetings/{source_id}").json()
    assert saved["status"] == "result_ready" and saved["source_type"] == "video"
    assert saved["title"] == "Облачная встреча" and saved["meeting_date"] == "2026-12-16"
    assert saved["original_filename"] == filename and saved["original_text"] == provider.transcript
    assert saved["result"]["summary"] and saved["result"]["action_items"]
    assert client.get(f"/api/meetings/{source_id}/source").headers["content-type"] == "audio/wav"
    assert [url.host for url in requests] == ["cloud-api.yandex.net"] * 2 + ["downloader.disk.yandex.ru", redirect_host]

    assert client.post(VIDEO_UPLOAD, files={"file": ("renamed." + filename.split(".")[1], binary)}).status_code == 409
    assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == 409
    assert len(client.get("/api/meetings").json()) == len(list(settings.storage_dir.iterdir())) == 1
    extract.assert_called_once()
    assert provider.transcriptions == 1 and len(provider.analyses) == 1

    assert register(client, "other-import@example.com").status_code == 201
    assert client.get(f"/api/meetings/{source_id}").status_code == 404
    assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == 201
    assert provider.transcriptions == extract.call_count == 2


def test_concurrent_imports_start_only_one_transcription(client, settings, videos, mock_disk):
    provider = OfflineVideoStub()
    client.app.state.ai_provider = provider
    assert register(client).status_code == 201
    mock_disk(disk_file("sample.mp4", (videos / "sample.mp4").read_bytes()))

    def import_file():
        return client.post(IMPORT, json={"url": PUBLIC_URL}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(import_file), pool.submit(import_file)
        assert sorted([first.result(), second.result()]) == [201, 409]
    assert provider.transcriptions == 1 and len(provider.analyses) == 1
    assert len(list(settings.storage_dir.iterdir())) == 1


def test_import_requires_login_before_download(client, mock_disk):
    requests = mock_disk(lambda _: pytest.fail("unauthenticated outbound request"))
    assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == 401
    assert not requests


@pytest.mark.parametrize("link", [
    "https://other.example/d/file", "http://disk.yandex.ru/d/file", "https://disk.yandex.ru:8000/d/file",
    "https://disk.yandex.ru/d/file/nested", "https://disk.yandex.ru@other.example/d/file",
])
def test_import_rejects_unsupported_link_before_download(client, mock_disk, link):
    assert register(client).status_code == 201
    requests = mock_disk(lambda _: pytest.fail("outbound request for an invalid link"))
    assert client.post(IMPORT, json={"url": link}).status_code == 422
    assert not requests


@pytest.mark.parametrize(("metadata", "expected"), [
    ({"type": "dir"}, 422), ({"type": "file", "name": "test.txt", "size": 10}, 415),
    ({"type": "file", "name": "test.mp4", "size": 100_000_001}, 413),
    ({"type": "file", "name": "test.webm", "size": 0}, 400),
])
def test_import_rejects_unsupported_public_resource(client, mock_disk, metadata, expected):
    assert register(client).status_code == 201
    requests = mock_disk(lambda _: httpx2.Response(200, json=metadata))
    assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == expected
    assert len(requests) == 1


@pytest.mark.parametrize(("provider_status", "client_status"), [(403, 422), (404, 422), (429, 503), (500, 502)])
def test_import_reports_resource_access_errors(client, mock_disk, provider_status, client_status):
    assert register(client).status_code == 201
    mock_disk(lambda _: httpx2.Response(provider_status, json={"message": "provider-internal details"}))
    response = client.post(IMPORT, json={"url": PUBLIC_URL})
    assert response.status_code == client_status and "Яндекс Диск" in response.json()["detail"]
    assert "provider-internal" not in response.text


@pytest.mark.parametrize(("kind", "expected"), [("untrusted", 502), ("timeout", 504), ("truncated", 422), ("corrupt", 422)])
def test_import_failure_cleans_files_and_does_not_queue_ai(client, settings, mock_disk, kind, expected):
    assert register(client).status_code == 201
    provider = OfflineVideoStub()
    client.app.state.ai_provider = provider

    def failure(request):
        assert str(request.url) == DOWNLOAD_URL
        if kind == "untrusted":
            return httpx2.Response(302, headers={"Location": "https://outside.example/media"})
        if kind == "timeout":
            raise httpx2.ReadTimeout("synthetic deadline", request=request)
        if kind == "truncated":
            return payload(b"abc")
        return payload(b"not-a-real-video")

    requests = mock_disk(disk_file("sample.mp4", b"not-a-real-video", download=failure))
    assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == expected
    assert len(requests) == 3
    assert client.get("/api/meetings").json() == []
    assert not list(settings.storage_dir.iterdir())
    assert provider.transcriptions == 0 and not provider.analyses


def test_import_enforces_size_on_stream_without_content_length(settings, mock_disk):
    settings = replace(settings, max_video_bytes=16)
    app = create_app(settings, ai_provider=OfflineVideoStub())
    oversized = b"x" * 17
    mock_disk(disk_file("sample.mp4", oversized, download=lambda _: payload(oversized), declared_size=12))
    with TestClient(app) as client:
        assert register(client).status_code == 201
        assert client.post(IMPORT, json={"url": PUBLIC_URL}).status_code == 413
        assert client.get("/api/meetings").json() == []
    assert not list(settings.storage_dir.iterdir())
