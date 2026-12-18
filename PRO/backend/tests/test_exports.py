from __future__ import annotations

import io
import zipfile

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.exporters import safe_export_filename
from tests.conftest import register


MEETING_TEXT = (
    "Рабочая планёрка команды. Анна и Максим обсудили запуск продукта. "
    "Максим подготовит первый вариант в четверг. Решили проверить результат."
)


def _ready_meeting(client: TestClient, title: str = "Русская встреча") -> dict:
    assert register(client).status_code == 201
    created = client.post("/api/meetings", json={
        "title": title,
        "meeting_date": "2026-10-14",
        "selected_type": "work_planning",
        "text": MEETING_TEXT,
    })
    assert created.status_code == 201
    meeting_id = created.json()["id"]
    analyzed = client.post(f"/api/meetings/{meeting_id}/analyze")
    assert analyzed.status_code == 202
    ready = client.get(f"/api/meetings/{meeting_id}")
    assert ready.json()["status"] == "result_ready"
    return ready.json()


def _pdf_text(content: bytes) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages)


def _docx_text(content: bytes) -> str:
    document = Document(io.BytesIO(content))
    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    tables = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    return "\n".join(paragraphs + tables)


def test_exports_pdf_and_docx_with_russian_text(client):
    meeting = _ready_meeting(client)
    pdf = client.get(f"/api/meetings/{meeting['id']}/export?format=pdf")
    docx = client.get(f"/api/meetings/{meeting['id']}/export?format=docx")

    assert pdf.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF")
    assert "Результат тестовой встречи" in _pdf_text(pdf.content)
    assert "Поручения" in _pdf_text(pdf.content)

    assert docx.status_code == 200
    assert docx.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert zipfile.is_zipfile(io.BytesIO(docx.content))
    assert "Результат тестовой встречи" in _docx_text(docx.content)
    document = Document(io.BytesIO(docx.content))
    assert any(table.rows[0].cells[1].text == "Поручение" for table in document.tables if table.rows)


def test_export_uses_current_edited_result_and_not_initial(client):
    meeting = _ready_meeting(client)
    current = meeting["result"]
    current["title"] = "Исправленный пользователем заголовок"
    current["summary"] = "Ручная версия краткого содержания."
    current["decisions"] = ["Ручное решение"]
    saved = client.put(f"/api/meetings/{meeting['id']}/result", json={"result": current})
    assert saved.status_code == 200

    for format_name, extractor in (("pdf", _pdf_text), ("docx", _docx_text)):
        response = client.get(f"/api/meetings/{meeting['id']}/export?format={format_name}")
        text = extractor(response.content)
        assert "Ручная версия краткого содержания" in text
        assert "Ручное решение" in text
        assert "Команда обсудила материал встречи" not in text
        assert "проверено пользователем" in text


def test_export_empty_sections_and_unspecified_values(client):
    meeting = _ready_meeting(client)
    result = meeting["result"]
    result["decisions"] = []
    result["action_items"] = []
    assert client.put(f"/api/meetings/{meeting['id']}/result", json={"result": result}).status_code == 200
    text = _pdf_text(client.get(f"/api/meetings/{meeting['id']}/export?format=pdf").content)
    assert "В материалах встречи решения не найдены" in text
    assert "В материалах встречи поручения не найдены" in text

    result["action_items"] = [{
        "text": "Уточнить параметры",
        "assignee": "",
        "deadline": "Не указано",
        "status": "not_started",
        "source_fragment": "Нужно уточнить параметры",
        "needs_review": True,
    }]
    assert client.put(f"/api/meetings/{meeting['id']}/result", json={"result": result}).status_code == 200
    text = _docx_text(client.get(f"/api/meetings/{meeting['id']}/export?format=docx").content)
    assert text.count("Не указан") >= 2
    assert "Требует проверки" in text


def test_source_is_opt_in_and_starts_in_separate_docx_section(client):
    meeting = _ready_meeting(client)
    without = client.get(f"/api/meetings/{meeting['id']}/export?format=docx")
    with_source = client.get(f"/api/meetings/{meeting['id']}/export?format=docx&include_source=true")
    assert "Исходный текст встречи" not in _docx_text(without.content)
    assert "Исходный текст встречи" in _docx_text(with_source.content)
    assert "Рабочая планёрка команды" in _docx_text(with_source.content)
    with zipfile.ZipFile(io.BytesIO(with_source.content)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert 'w:type="page"' in document_xml


def test_long_multipage_tasks_wrap_and_repeat_headers(client):
    meeting = _ready_meeting(client)
    result = meeting["result"]
    result["action_items"] = [{
        "text": f"Поручение {index}: " + "подробно проверить все требования и подготовить подтверждение " * 5,
        "assignee": "Анна Коваль",
        "deadline": "31.10.2026",
        "status": "in_progress" if index % 2 else "not_started",
        "source_fragment": "Короткий фрагмент исходного текста",
        "needs_review": index % 3 == 0,
    } for index in range(1, 36)]
    assert client.put(f"/api/meetings/{meeting['id']}/result", json={"result": result}).status_code == 200

    pdf = client.get(f"/api/meetings/{meeting['id']}/export?format=pdf")
    reader = PdfReader(io.BytesIO(pdf.content))
    assert len(reader.pages) > 1
    assert sum("Поручение" in (page.extract_text() or "") for page in reader.pages) > 1
    assert "подготовить подтверждение" in _pdf_text(pdf.content)

    docx = client.get(f"/api/meetings/{meeting['id']}/export?format=docx")
    assert "подготовить подтверждение" in _docx_text(docx.content)
    with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "w:tblHeader" in document_xml
    assert "w:cantSplit" in document_xml


def test_export_requires_owner_and_ready_result(client, app):
    meeting = _ready_meeting(client)
    client.post("/api/auth/logout")
    assert register(client, email="other@example.com", name="Другой").status_code == 201
    assert client.get(f"/api/meetings/{meeting['id']}/export?format=pdf").status_code == 404

    created = client.post("/api/meetings", json={
        "title": "Без результата",
        "selected_type": "universal",
        "text": MEETING_TEXT,
    })
    assert client.get(f"/api/meetings/{created.json()['id']}/export?format=pdf").status_code == 409


def test_safe_filename_and_repeated_export_leaves_no_files(client, settings):
    meeting = _ready_meeting(client, title="../../Проект: запуск? * финал")
    before = sorted(path.relative_to(settings.storage_dir) for path in settings.storage_dir.rglob("*") if path.is_file())
    first = client.get(f"/api/meetings/{meeting['id']}/export?format=pdf")
    second = client.get(f"/api/meetings/{meeting['id']}/export?format=pdf")
    after = sorted(path.relative_to(settings.storage_dir) for path in settings.storage_dir.rglob("*") if path.is_file())
    assert first.content == second.content or (first.content.startswith(b"%PDF") and second.content.startswith(b"%PDF"))
    assert before == after
    disposition = first.headers["content-disposition"]
    assert ".." not in disposition and "/" not in disposition and "\\" not in disposition

    name = safe_export_filename("../../Очень важная встреча: финал?", None, "docx")
    assert name == "result-vstrechi_ochen-vazhnaya-vstrecha-final.docx"
    assert len(safe_export_filename("я" * 500, None, "pdf")) <= 101


def test_interview_and_universal_exports_only_relevant_sections(client):
    meeting = _ready_meeting(client)
    result = meeting["result"]
    result.update({
        "meeting_type": "interview",
        "title": "Собеседование разработчика",
        "details": {
            "vacancy": "Backend-разработчик",
            "candidate_name": "Иван Петров",
            "experience": ["Python, 5 лет"],
            "skills": ["FastAPI"],
            "evidenced_strengths": ["Показал рабочий проект"],
            "concerns": ["Требуется уточнить доступность"],
            "salary_expectations": "200 000 рублей",
            "possible_start_date": "1 ноября",
            "candidate_questions": ["Как устроена команда?"],
            "agreements": ["Отправить тестовое задание"],
            "hiring_score": "10/10",
            "hire_decision": "Нанять",
        },
    })
    assert client.put(f"/api/meetings/{meeting['id']}/result", json={"result": result}).status_code == 200
    for format_name, extractor in (("pdf", _pdf_text), ("docx", _docx_text)):
        text = extractor(client.get(f"/api/meetings/{meeting['id']}/export?format={format_name}").content)
        assert "Backend-разработчик" in text and "Иван Петров" in text
        assert "Показал рабочий проект" in text and "Как устроена команда" in text
        assert "10/10" not in text and "Нанять" not in text
        assert "Проблемы и риски" not in text

    result.update({"meeting_type": "universal", "title": "Общая встреча", "details": {"vacancy": "Не выводить"}})
    assert client.put(f"/api/meetings/{meeting['id']}/result", json={"result": result}).status_code == 200
    for format_name, extractor in (("pdf", _pdf_text), ("docx", _docx_text)):
        text = extractor(client.get(f"/api/meetings/{meeting['id']}/export?format={format_name}").content)
        assert "Общая встреча" in text
        assert "Вакансия" not in text and "Не выводить" not in text
