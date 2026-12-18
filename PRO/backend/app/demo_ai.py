"""Public provider. All inference passes through a previously reserved stage."""

from __future__ import annotations

import json
import math
import re
import wave

from openai import DefaultHttpxClient, OpenAI

from .ai import AIProcessingError, COMMON_RULES, OpenAIProvider, TYPE_LABELS, summary_messages
from .demo_budget import (
    CONTROL_ERROR, DETECT, INPUT_ERROR, SUMMARY, TEXT_LIMITS, TRANSCRIBE, DemoDenied,
)

TEXT_MODEL = "gpt-6.1-terra"
AUDIO_MODEL = "gpt-transcribe"
# A byte-level tokenizer cannot emit more content tokens than UTF-8 bytes.
# Leave space for server-defined role/message delimiters and JSON response format.
FRAME_TOKENS = 384
CONTEXT_BYTES = 600
CLASSIFIER_BYTES = 1120
AUDIO_BYTES = 9_600_000 + 4096
NO_SPEECH = re.compile(r"(?:\s|[♪♫….,!?:;]|\[(?:музыка|тишина|без речи|music|silence)\]|\((?:музыка|тишина|без речи|music|silence)\))*", re.I)


def input_upper(system: str, prompt: str) -> int:
    return len(system.encode("utf-8")) + len(prompt.encode("utf-8")) + FRAME_TOKENS


def validate_context(context: str | None):
    if context and len(context.encode("utf-8")) > CONTEXT_BYTES:
        raise DemoDenied("Контекст слишком длинный для демонстрации. Сократите комментарий")


def validate_summary(text: str, context: str | None, meeting_type: str | None = None):
    validate_context(context)
    types = (meeting_type,) if meeting_type in TYPE_LABELS else TYPE_LABELS
    if not text.strip() or any(input_upper(*summary_messages(text, kind, context)) > TEXT_LIMITS[SUMMARY][0]
                               for kind in types):
        raise DemoDenied(INPUT_ERROR)


class DemoProvider(OpenAIProvider):
    analysis_attempts = 1
    propagate_processing_error = True

    def __init__(self, budget, *, key=None, client=None):
        self.budget = budget
        self.client = client
        self.simulated = client is not None
        if key:
            self.client = OpenAI(
                api_key=key, base_url="https://api.openai.com/v1", timeout=45.0, max_retries=0,
                http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False),
            )

    def processing_mode(self):
        try:
            if self.client is not None and self.budget.snapshot()["enabled"]:
                return "offline" if self.simulated else "live"
        except DemoDenied:
            pass
        return "disabled"

    def _require_client(self):
        if self.client is None:
            raise DemoDenied(CONTROL_ERROR, 503)

    def detect_type(self, text, context):
        validate_context(context)
        excerpt = text.encode("utf-8")[:CLASSIFIER_BYTES].decode("utf-8", errors="ignore")
        return super().detect_type(excerpt, context)

    def analyze(self, text, meeting_type, context):
        validate_summary(text, context, meeting_type)
        return super().analyze(text, meeting_type, context)

    def transcribe(self, audio_path, duration_seconds):
        self._require_client()
        try:
            with wave.open(str(audio_path), "rb") as wav:
                frames = wav.getnframes()
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
                    raise wave.Error
                if (not 0 < frames <= 4_800_000 or not 2 * frames <= audio_path.stat().st_size <= AUDIO_BYTES
                        or len(wav.readframes(frames)) != 2 * frames):
                    raise wave.Error
        except (wave.Error, EOFError, OSError):
            raise DemoDenied("Не удалось проверить WAV длительностью до пяти минут") from None
        with audio_path.open("rb") as source:
            self.budget.start(TRANSCRIBE)
            try:
                raw = self.client.audio.transcriptions.with_raw_response.create(
                    model=AUDIO_MODEL, file=("meeting.wav", source, "audio/wav"), response_format="json",
                )
                result = raw.http_response.json()
                transcript = result["text"].strip()
                languages = result.get("languages")
                billed_seconds = (result.get("usage") or {}).get("seconds")
                cost = math.ceil(billed_seconds) * 75 if (
                    type(billed_seconds) in (float, int) and math.isfinite(billed_seconds) and billed_seconds > 0
                ) else None
            except Exception as error:
                self.budget.settle(TRANSCRIBE, None, getattr(error, "request_id", None))
                raise AIProcessingError("Запрос расшифровки завершился ошибкой. Повтор отключён") from None
        if cost is None:
            # A successful response and validated input establish the maximum duration.
            # Book the conservative rounded normalized duration when seconds aren't supplied.
            cost = math.ceil(frames / 16000) * 75
        self.budget.settle(TRANSCRIBE, cost, raw.headers.get("x-request-id"))
        return "" if languages == [] or not transcript or NO_SPEECH.fullmatch(transcript) else transcript

    def _json_response(self, system, prompt):
        self._require_client()
        stage = DETECT if system == COMMON_RULES else SUMMARY
        input_limit, output_limit = TEXT_LIMITS[stage]
        if input_upper(system, prompt) > input_limit:
            raise DemoDenied(INPUT_ERROR)
        self.budget.start(stage)
        try:
            raw = self.client.responses.with_raw_response.create(
                model=TEXT_MODEL, input=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                text={"format": {"type": "json_object"}}, reasoning={"effort": "low"},
                max_output_tokens=output_limit, service_tier="default", truncation="disabled", store=False,
                extra_body={"prompt_cache_options": {"mode": "explicit"}},
            )
            response = raw.parse()
            usage = response.usage
            cost = text_cost(usage, input_limit, output_limit)
            if (response.model != TEXT_MODEL and not response.model.startswith(TEXT_MODEL + "-")
                    or response.service_tier != "default"):
                cost = -1
        except Exception as error:
            self.budget.settle(stage, None, getattr(error, "request_id", None))
            raise AIProcessingError("Запрос анализа завершился ошибкой. Повтор отключён") from None
        self.budget.settle(stage, cost, raw.headers.get("x-request-id"))
        if response.status != "completed" or cost is None:
            raise AIProcessingError("Модель не вернула подтверждённый результат. Повтор отключён")
        try:
            result = json.loads(response.output_text)
            if stage == SUMMARY and (
                not isinstance(result, dict) or not isinstance(result.get("summary"), str)
                or not result["summary"].strip() or any(not isinstance(result.get(field), list)
                                                         for field in ("decisions", "action_items", "open_questions"))
            ):
                raise ValueError
            return result
        except ValueError:
            raise AIProcessingError("Модель не вернула читаемый результат. Повтор отключён") from None


def text_cost(usage, input_limit, output_limit):
    if usage is None:
        return None
    incoming, outgoing = usage.input_tokens, usage.output_tokens
    if type(incoming) is not int or type(outgoing) is not int or min(incoming, outgoing) < 0:
        return None
    if incoming > input_limit or outgoing > output_limit:
        return -1  # Unexpected provider billing envelope. Pause and retain the hold.
    details = usage.input_tokens_details
    write_details = getattr(details, "cache_write_tokens_details", None)
    if getattr(write_details, "ttl_12h_tokens", 0):
        return -1
    cached = getattr(details, "cached_tokens", 0) or 0
    writes = getattr(details, "cache_write_tokens", None)
    if type(cached) is not int or not 0 <= cached <= incoming:
        return None
    if writes is None:
        writes = incoming - cached  # Use the higher rate when the split is absent from the receipt.
    if type(writes) is not int or writes < 0 or cached + writes > incoming:
        return None
    return (100 * (incoming - cached - writes) + 5 * cached + 125 * writes + 500 * outgoing + 99) // 100
