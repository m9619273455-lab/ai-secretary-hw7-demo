from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import Detection
from app.config import Settings
from app.main import create_app


class FakeAI:
    def transcribe(self, audio_path, duration_seconds):
        return "Расшифровка тестовой аудиозаписи встречи с достаточным количеством текста."

    def detect_type(self, text: str, context: str | None) -> Detection:
        lowered = text.lower()
        if "кандидат" in lowered or "ваканси" in lowered:
            return Detection(meeting_type="interview", confidence="high", explanation="Обсуждается кандидат и вакансия")
        if "спринт" in lowered or "планёр" in lowered:
            confidence = "medium" if "неуверенно" in lowered else "high"
            return Detection(meeting_type="work_planning", confidence=confidence, explanation="Обсуждаются рабочие задачи")
        return Detection(meeting_type="universal", confidence="low", explanation="Явные признаки специального типа не найдены")

    def analyze(self, text: str, meeting_type: str, context: str | None):
        details = {}
        if meeting_type == "work_planning":
            details = {"problems_risks": ["Риск задержки макета"], "next_meeting_mention": "В четверг"}
        elif meeting_type == "interview":
            details = {
                "vacancy": "Backend-разработчик",
                "candidate_name": "Иван",
                "experience": ["Python"],
                "skills": ["FastAPI"],
                "evidenced_strengths": ["Привёл пример проекта"],
                "concerns": [],
                "salary_expectations": "Не указаны",
                "possible_start_date": "Не указана",
                "candidate_questions": [],
                "agreements": ["Отправить тестовое задание"],
            }
        return {
            "meeting_type": meeting_type,
            "title": "Результат тестовой встречи",
            "meeting_date": None,
            "participants": ["Анна", "Максим"],
            "summary": "Команда обсудила материал встречи.",
            "topics": ["План работ"],
            "decisions": ["Проверить первый вариант"],
            "action_items": [{
                "text": "Подготовить первый вариант",
                "assignee": "Максим",
                "deadline": "В четверг",
                "status": "not_started",
                "source_fragment": "Максим, подготовь первый вариант в четверг",
                "needs_review": False,
            }],
            "open_questions": ["Нужен ли дополнительный тест?"],
            "next_steps": ["Проверить результат"],
            "warnings": [],
            "details": details,
        }


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        storage_dir=tmp_path / "uploads",
        openai_api_key=None,
        openai_text_model="test-model",
        session_cookie_secure=False,
        frontend_origin="http://testserver",
    )


@pytest.fixture
def app(settings):
    return create_app(settings, ai_provider=FakeAI())


@pytest.fixture
def client(app):
    with TestClient(app) as value:
        yield value


def register(client: TestClient, email: str = "anna@example.com", name: str = "Анна"):
    return client.post("/api/auth/register", json={
        "name": name,
        "email": email,
        "password": "password123",
        "password_repeat": "password123",
    })
