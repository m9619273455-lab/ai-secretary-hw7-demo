from app.ai import prepare_result_payload


def test_prepare_result_payload_handles_nullable_ai_fields():
    payload = prepare_result_payload({
        "meeting_type": "work_planning",
        "title": None,
        "summary": None,
        "participants": None,
        "topics": "План запуска",
        "decisions": None,
        "action_items": [{"text": "Проверить макет", "assignee": None, "deadline": None, "status": "pending"}],
        "open_questions": None,
        "next_steps": None,
        "warnings": None,
        "details": None,
    })
    assert payload["title"] == "Без названия"
    assert payload["topics"] == ["План запуска"]
    assert payload["participants"] == []
    assert payload["details"] == {}
    assert payload["action_items"][0]["assignee"] == "Не указан"
    assert payload["action_items"][0]["deadline"] == "Не указан"
