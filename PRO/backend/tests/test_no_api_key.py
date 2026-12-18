from fastapi.testclient import TestClient

from app.main import create_app
from .conftest import register
from .test_meetings import create_meeting


def test_app_works_without_api_key_and_reports_clear_error(settings):
    app = create_app(settings, ai_provider=None)
    with TestClient(app) as client:
        assert register(client).status_code == 201
        meeting_id = create_meeting(client).json()["id"]
        assert client.post(f"/api/meetings/{meeting_id}/analyze").status_code == 202
        meeting = client.get(f"/api/meetings/{meeting_id}").json()
        assert meeting["status"] == "processing_error"
        assert "API-ключ" in meeting["error_message"]
