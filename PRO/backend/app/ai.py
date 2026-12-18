from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

from .config import Settings
from .audio import split_audio


class AIConfigurationError(RuntimeError):
    pass


class AIProcessingError(RuntimeError):
    pass


class Detection(BaseModel):
    meeting_type: str
    confidence: str
    explanation: str


class ActionItem(BaseModel):
    text: str
    assignee: str = "Не указан"
    deadline: str = "Не указан"
    status: str = "not_started"
    source_fragment: str = ""
    needs_review: bool = False


class StructuredResult(BaseModel):
    meeting_type: str
    title: str
    meeting_date: str | None = None
    participants: list[str] = Field(default_factory=list)
    summary: str
    topics: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class AIProvider(Protocol):
    def detect_type(self, text: str, context: str | None) -> Detection: ...
    def analyze(self, text: str, meeting_type: str, context: str | None) -> dict[str, Any]: ...
    def transcribe(self, audio_path: Path, duration_seconds: int) -> str: ...


def video_actions_with_evidence(text: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    transcript = " ".join(text.casefold().split())
    verified = []
    for item in items:
        excerpt = item.get("source_fragment")
        quote = " ".join(excerpt.casefold().split()) if isinstance(excerpt, str) else ""
        if not quote or quote not in transcript:
            continue
        task = dict(item)
        for field in ("assignee", "deadline"):
            value = task.get(field)
            name = " ".join(value.casefold().split()) if isinstance(value, str) else ""
            if name and name != "не указан" and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", quote):
                task[field] = value.strip()
            else:
                task[field] = "Не указан"
                if name and name != "не указан":
                    task["needs_review"] = True
        verified.append(task)
    return verified


TYPE_LABELS = {
    "work_planning": "рабочая планёрка",
    "interview": "собеседование",
    "universal": "универсальная встреча",
}


COMMON_RULES = """
Работай только с переданным материалом. Не придумывай факты, решения, поручения,
ответственных и сроки. Различай обсуждение, предложение, решение и поручение.
Если ответственный или срок не назван, используй строку «Не указан».
Верни только JSON без markdown. Все пользовательские поля пиши на языке материала.
Для каждого поручения добавь короткий source_fragment и needs_review.
""".strip()


SUMMARY_RULES = """
В decisions помещай только принятые решения. Объединяй решение и его условия,
ограничения и оговорки в одном пункте. Оставшиеся в черновике варианты могут быть
уточнением границ выбранного варианта. Разделяй пункты только для самостоятельных решений.
Если вопрос «оставили открытым» или его «обсудим отдельно», запиши сам вопрос в
open_questions и не дублируй перенос обсуждения в decisions. Сохрани в decisions
отдельное согласованное действие, если участники действительно его приняли.
Например, утверждённая проверка двух вариантов — решение, а выбор варианта до
получения результатов остаётся открытым вопросом.
В action_items сохрани все подтверждённые поручения, включая поручения без ответственного
или срока. В source_fragment цитируй текст дословно и включай ответственного и срок, если
они названы. Для отсутствующего срока укажи «Не указан», даже если рядом названы сроки
других поручений.
""".strip()


TYPE_DETAILS = {
    "work_planning": "В details добавь problems_risks и next_meeting_mention.",
    "interview": (
        "В details добавь vacancy, candidate_name, experience, skills, evidenced_strengths, "
        "concerns, salary_expectations, possible_start_date, candidate_questions, agreements. "
        "Не принимай решение о найме, не ставь балл и не оценивай личные защищённые признаки."
    ),
    "universal": "В details не добавляй неподтверждённые сведения.",
}


def summary_messages(text: str, meeting_type: str, context: str | None) -> tuple[str, str]:
    prompt = (
        f"Оформи результат типа {TYPE_LABELS[meeting_type]}. {TYPE_DETAILS[meeting_type]} "
        "Обязательные поля: meeting_type, title, meeting_date, participants, summary, topics, "
        "decisions, action_items, open_questions, next_steps, warnings, details. "
        "action_items: text, assignee, deadline, status, source_fragment, needs_review.\n"
        f"Контекст: {context or 'не указан'}\nМатериал:\n{text}"
    )
    return f"{COMMON_RULES}\n\n{SUMMARY_RULES}", prompt


def normalize_action_status(value: Any) -> str | None:
    """Map common model wording to the four statuses used by the UI."""
    if not isinstance(value, str):
        return None
    key = "_".join(value.strip().lower().replace("-", " ").split())
    return {
        "not_started": "not_started",
        "not_yet_started": "not_started",
        "pending": "not_started",
        "planned": "not_started",
        "todo": "not_started",
        "to_do": "not_started",
        "не_начато": "not_started",
        "не_начата": "not_started",
        "in_progress": "in_progress",
        "inprogress": "in_progress",
        "started": "in_progress",
        "ongoing": "in_progress",
        "в_работе": "in_progress",
        "в_процессе": "in_progress",
        "done": "done",
        "completed": "done",
        "complete": "done",
        "finished": "done",
        "готово": "done",
        "выполнено": "done",
        "cancelled": "cancelled",
        "canceled": "cancelled",
        "отменено": "cancelled",
    }.get(key)


def prepare_result_payload(payload: Any) -> dict[str, Any]:
    """Make common nullable/loosely typed JSON values safe for our editor schema."""
    if not isinstance(payload, dict):
        return {}
    prepared = dict(payload)
    def as_text(value: Any, default: str = "") -> str:
        if value is None:
            return default
        if isinstance(value, str):
            return value
        if isinstance(value, (int, float, bool)):
            return str(value)
        return default

    def as_text_list(value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            value = [value]
        return [item for item in (as_text(entry).strip() for entry in value) if item]

    for key in ("participants", "topics", "decisions", "open_questions", "next_steps", "warnings"):
        value = prepared.get(key)
        prepared[key] = as_text_list(value)
    details = prepared.get("details")
    prepared["details"] = details if isinstance(details, dict) else {}
    prepared["meeting_type"] = as_text(prepared.get("meeting_type"), "universal")
    prepared["title"] = as_text(prepared.get("title"), "Без названия")
    prepared["summary"] = as_text(prepared.get("summary"), "Краткое содержание не сформировано")
    if prepared.get("meeting_date") is not None:
        prepared["meeting_date"] = as_text(prepared.get("meeting_date")) or None
    raw_items = prepared.get("action_items", [])
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    normalized_items: list[dict[str, Any]] = []
    for raw_item in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        item["text"] = as_text(item.get("text"), "Поручение требует уточнения")
        item["assignee"] = as_text(item.get("assignee"), "Не указан")
        item["deadline"] = as_text(item.get("deadline"), "Не указан")
        item["status"] = as_text(item.get("status"), "not_started")
        item["source_fragment"] = as_text(item.get("source_fragment"))
        item["needs_review"] = bool(item.get("needs_review", False))
        normalized_items.append(item)
    prepared["action_items"] = normalized_items
    return prepared


class OpenAIProvider:
    analysis_attempts = 2
    propagate_processing_error = False

    def __init__(self, settings: Settings):
        if not settings.openai_api_key:
            raise AIConfigurationError("AI отключён в учебной версии HW7-02A. API-ключ не используется")
        # Keep a single provider call bounded; `analyze()` owns the safe retry.
        # The SDK's default timeout/retries can otherwise outlive the UI polling window.
        self.client = OpenAI(api_key=settings.openai_api_key, timeout=45.0, max_retries=0)
        self.model = settings.openai_text_model
        self.transcription_model = settings.openai_transcription_model

    def _transcribe_one(self, path: Path) -> str:
        try:
            with path.open("rb") as audio_file:
                response = self.client.audio.transcriptions.create(
                    model=self.transcription_model,
                    file=audio_file,
                    response_format="text",
                )
            text = response if isinstance(response, str) else getattr(response, "text", "")
            return str(text or "").strip()
        except Exception as exc:
            raise AIProcessingError("AI недоступен для расшифровки аудио. Попробуйте ещё раз") from exc

    def transcribe(self, audio_path: Path, duration_seconds: int) -> str:
        if not self.transcription_model.strip():
            raise AIConfigurationError("Модель расшифровки не настроена. Добавьте OPENAI_TRANSCRIPTION_MODEL в .env")
        # Keep a single request for ordinary recordings. If a provider rejects a
        # long file, retry as ordered 15-minute chunks and join without guessing speakers.
        try:
            return self._transcribe_one(audio_path)
        except AIProcessingError as first_error:
            if duration_seconds <= 15 * 60 and audio_path.stat().st_size <= 24 * 1024 * 1024:
                raise
            chunks = split_audio(audio_path, duration_seconds)
            try:
                parts = []
                for index, chunk in enumerate(chunks, start=1):
                    try:
                        parts.append(self._transcribe_one(chunk))
                    except AIProcessingError as exc:
                        raise AIProcessingError(f"Не удалось расшифровать часть аудиозаписи №{index}") from exc
            finally:
                for chunk in chunks:
                    chunk.unlink(missing_ok=True)
                if chunks:
                    chunks[0].parent.rmdir()
            transcript = "\n\n".join(part for part in parts if part).strip()
            if not transcript:
                raise AIProcessingError("В аудиозаписи не удалось обнаружить речь") from first_error
            return transcript

    def _json_response(self, system: str, user: str) -> dict[str, Any]:
        try:
            response = self.client.responses.create(
                model=self.model,
                input=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                text={"format": {"type": "json_object"}},
            )
            return json.loads(response.output_text)
        except Exception as exc:
            raise AIProcessingError("AI временно недоступен. Попробуйте повторить анализ") from exc

    def detect_type(self, text: str, context: str | None) -> Detection:
        payload = self._json_response(
            COMMON_RULES,
            "Определи тип встречи: work_planning, interview или universal. "
            "Верни meeting_type, confidence (high, medium или low), explanation.\n"
            f"Контекст: {context or 'не указан'}\nМатериал:\n{text}",
        )
        try:
            detection = Detection.model_validate(payload)
        except ValidationError as exc:
            raise AIProcessingError("AI вернул некорректный ответ определения типа") from exc
        if detection.meeting_type not in TYPE_LABELS or detection.confidence not in {"high", "medium", "low"}:
            raise AIProcessingError("AI вернул неизвестный тип или уровень уверенности")
        return detection

    def analyze(self, text: str, meeting_type: str, context: str | None) -> dict[str, Any]:
        system, prompt = summary_messages(text, meeting_type, context)
        last_error: Exception | None = None
        for _ in range(self.analysis_attempts):
            try:
                payload = prepare_result_payload(self._json_response(system, prompt))
                result = StructuredResult.model_validate(payload)
                if result.meeting_type != meeting_type:
                    result.meeting_type = meeting_type
                normalized = result.model_dump()
                for item in normalized["action_items"]:
                    mapped = normalize_action_status(item.get("status"))
                    if mapped is None:
                        item["status"] = "not_started"
                        item["needs_review"] = True
                    else:
                        item["status"] = mapped
                return normalized
            except (ValidationError, AIProcessingError) as exc:
                if self.propagate_processing_error and isinstance(exc, AIProcessingError):
                    raise
                last_error = exc
                if isinstance(exc, ValidationError):
                    # Keep diagnostics useful without logging meeting contents.
                    import logging
                    logging.getLogger(__name__).warning("AI result schema validation errors: %s", exc.error_count())
        if self.analysis_attempts == 1:
            raise AIProcessingError("Конспект не сформирован. Повторы отключены для контрольного прогона") from last_error
        raise AIProcessingError("AI дважды вернул результат с неверной структурой") from last_error


def build_provider(settings: Settings) -> AIProvider:
    return OpenAIProvider(settings)
