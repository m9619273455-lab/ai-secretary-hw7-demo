from fastapi.testclient import TestClient

from .conftest import register


TEXT = "Команда обсудила следующий спринт. Максим подготовит первый вариант в четверг."


def create_meeting(client, selected_type="work_planning", text=TEXT):
    return client.post("/api/meetings", json={
        "title": "Планёрка",
        "meeting_date": "2026-10-14",
        "selected_type": selected_type,
        "context_comment": "Еженедельная встреча",
        "text": text,
    })


def test_create_list_update_and_filter_text_meeting(client):
    register(client)
    response = create_meeting(client)
    assert response.status_code == 201
    meeting = response.json()
    assert meeting["original_text"] == TEXT
    assert meeting["edited_text"] == TEXT
    updated = client.patch(f"/api/meetings/{meeting['id']}/text", json={"text": TEXT + " Решение подтверждено.", "selected_type": "universal"})
    assert updated.status_code == 200
    assert updated.json()["original_text"] == TEXT
    assert updated.json()["edited_text"].endswith("подтверждено.")
    assert len(client.get("/api/meetings?q=План&meeting_type=universal").json()) == 1


def test_user_cannot_see_or_change_another_users_meeting(app):
    first = TestClient(app)
    second = TestClient(app)
    register(first, "first@example.com", "Первый")
    meeting_id = create_meeting(first).json()["id"]
    register(second, "second@example.com", "Второй")
    assert second.get("/api/meetings").json() == []
    assert second.get(f"/api/meetings/{meeting_id}").status_code == 404
    assert second.patch(f"/api/meetings/{meeting_id}/text", json={"text": TEXT, "selected_type": "universal"}).status_code == 404
    assert second.get(f"/api/meetings/{meeting_id}/source").status_code == 404


def test_auto_detection_confirmation_and_analysis(client):
    register(client)
    meeting_id = create_meeting(client, "automatic", TEXT + " Неуверенно.").json()["id"]
    detection = client.post(f"/api/meetings/{meeting_id}/detect-type")
    assert detection.status_code == 200
    assert detection.json()["confidence"] == "medium"
    assert detection.json()["requires_confirmation"] is True
    assert client.post(f"/api/meetings/{meeting_id}/analyze").status_code == 409
    assert client.patch(f"/api/meetings/{meeting_id}/confirm-type", json={"meeting_type": "work_planning"}).status_code == 200
    assert client.post(f"/api/meetings/{meeting_id}/analyze").status_code == 202
    result = client.get(f"/api/meetings/{meeting_id}").json()
    assert result["status"] == "result_ready"
    assert result["result"]["action_items"][0]["assignee"] == "Максим"


def test_edit_full_result_and_preserve_initial(client):
    register(client)
    meeting_id = create_meeting(client).json()["id"]
    client.post(f"/api/meetings/{meeting_id}/analyze")
    meeting = client.get(f"/api/meetings/{meeting_id}").json()
    current = meeting["result"]
    current["summary"] = "Исправленное резюме"
    current["decisions"].append("Новое решение пользователя")
    current["action_items"][0]["status"] = "done"
    saved = client.put(f"/api/meetings/{meeting_id}/result", json={"result": current})
    assert saved.status_code == 200
    body = saved.json()
    assert body["result"]["summary"] == "Исправленное резюме"
    assert body["initial_result"]["summary"] != "Исправленное резюме"
    assert body["result"]["action_items"][0]["status"] == "done"


def test_edit_result_date_is_reflected_in_meeting_list(client):
    register(client)
    meeting_id = create_meeting(client).json()["id"]
    client.post(f"/api/meetings/{meeting_id}/analyze")
    edited = client.get(f"/api/meetings/{meeting_id}").json()["result"]
    edited["meeting_date"] = "2026-10-15"
    saved = client.put(f"/api/meetings/{meeting_id}/result", json={"result": edited})
    assert saved.status_code == 200
    assert saved.json()["meeting_date"] == "2026-10-15"
    listed = client.get("/api/meetings").json()
    assert next(item for item in listed if item["id"] == meeting_id)["meeting_date"] == "2026-10-15"


def test_duplicate_processing_is_rejected(client, app):
    register(client)
    meeting_id = create_meeting(client).json()["id"]
    with app.state.session_factory() as db:
        from app.models import Meeting
        meeting = db.get(Meeting, meeting_id)
        meeting.status = "analyzing"
        db.commit()
    response = client.post(f"/api/meetings/{meeting_id}/analyze")
    assert response.status_code == 409
    assert response.json()["detail"] == "Операция уже запущена"


def test_reanalysis_requires_confirmation_and_keeps_source(client):
    register(client)
    meeting_id = create_meeting(client).json()["id"]
    assert client.post(f"/api/meetings/{meeting_id}/analyze").status_code == 202
    meeting = client.get(f"/api/meetings/{meeting_id}").json()
    edited = meeting["result"]
    edited["summary"] = "Ручное исправление"
    assert client.put(f"/api/meetings/{meeting_id}/result", json={"result": edited}).status_code == 200

    warning = client.post(f"/api/meetings/{meeting_id}/analyze")
    assert warning.status_code == 409
    assert "Подтвердите повторный анализ" in warning.json()["detail"]

    rerun = client.post(f"/api/meetings/{meeting_id}/analyze?confirm_replace=true")
    assert rerun.status_code == 202
    refreshed = client.get(f"/api/meetings/{meeting_id}").json()
    assert refreshed["original_text"] == TEXT
    assert refreshed["result"]["summary"] != "Ручное исправление"
