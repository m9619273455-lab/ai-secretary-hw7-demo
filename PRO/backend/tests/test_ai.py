import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from app.ai import OpenAIProvider, normalize_action_status, video_actions_with_evidence


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pending", "not_started"),
        ("in progress", "in_progress"),
        ("completed", "done"),
        ("canceled", "cancelled"),
        ("в работе", "in_progress"),
        ("unknown model wording", None),
    ],
)
def test_normalize_action_status(raw, expected):
    assert normalize_action_status(raw) == expected


@pytest.mark.parametrize(
    ("discussion", "decisions", "questions", "rules"),
    [
        pytest.param(
            "Решили показать первый экран. Остальные экраны пока оставляем в резерве.",
            ["Показать первый экран, остальные оставить в резерве."], [],
            ["Объединяй решение и его условия, ограничения и оговорки в одном пункте"],
            id="conditions-in-one-decision",
        ),
        pytest.param(
            "Вопрос о подсказке оставили открытым. Нужна ли подсказка? Обсудим отдельно.",
            [], ["Нужна ли подсказка?"],
            ["«оставили открытым»", "«обсудим отдельно»", "не дублируй перенос обсуждения в decisions"],
            id="deferred-discussion-is-an-open-question",
        ),
        pytest.param(
            "Решили проверить обе версии. Какую версию выбрать? Обсудим отдельно.",
            ["Проверить обе версии."], ["Какую версию выбрать?"],
            ["Сохрани в decisions отдельное согласованное действие"],
            id="separate-action-remains-a-decision",
        ),
    ],
)
def test_summary_request_offline(settings, monkeypatch, discussion, decisions, questions, rules):
    timed_quote = "Координатор соберёт примеры до среды."
    untimed_quote = "Тестировщик проверит подписи."
    transcript = f"{discussion} {timed_quote} {untimed_quote}"
    tasks = [
        {"text": "Собрать примеры", "assignee": "Координатор", "deadline": "до среды", "source_fragment": timed_quote},
        {"text": "Проверить подписи", "assignee": "Тестировщик", "deadline": "Не указан", "source_fragment": untimed_quote},
    ]
    sdk = Mock()
    sdk.responses.create.return_value.output_text = json.dumps({
        "title": "Учебный прогон", "summary": "Подготовка интерфейса.",
        "decisions": decisions, "open_questions": questions, "action_items": tasks,
    })
    monkeypatch.setattr("app.ai.OpenAI", Mock(return_value=sdk))
    provider = OpenAIProvider(replace(settings, openai_api_key="test-only"))

    result = provider.analyze(transcript, "work_planning", None)

    sdk.responses.create.assert_called_once()
    request = sdk.responses.create.call_args.kwargs
    assert request["model"] == settings.openai_text_model
    system, material = request["input"]
    system_text = " ".join(system["content"].split())
    assert system["role"] == "system" and all(rule in system_text for rule in rules)
    assert "В source_fragment цитируй текст дословно" in system_text
    assert material["role"] == "user" and material["content"].endswith(f"Материал:\n{transcript}")
    assert result["decisions"] == decisions and result["open_questions"] == questions
    verified = video_actions_with_evidence(transcript, result["action_items"])
    assert [{field: action[field] for field in tasks[0]} for action in verified] == tasks
