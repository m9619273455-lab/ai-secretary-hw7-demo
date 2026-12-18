from __future__ import annotations

import json

from .models import Meeting, as_utc
from .schemas import MeetingDetail, MeetingSummary


def effective_type(meeting: Meeting) -> str | None:
    if meeting.selected_type != "automatic":
        return meeting.selected_type
    return meeting.confirmed_type or meeting.detected_type


def summary(meeting: Meeting) -> MeetingSummary:
    return MeetingSummary(
        id=meeting.id,
        title=meeting.title,
        meeting_date=meeting.meeting_date,
        original_filename=meeting.original_filename,
        selected_type=meeting.selected_type,
        effective_type=effective_type(meeting),
        source_type=meeting.source_type,
        source_origin=meeting.source_origin,
        status=meeting.status,
        created_at=as_utc(meeting.created_at),
        updated_at=meeting.updated_at,
        error_message=meeting.error_message,
        audio_duration_seconds=meeting.audio_duration_seconds,
    )


def detail(meeting: Meeting) -> MeetingDetail:
    result = meeting.result
    return MeetingDetail(
        **summary(meeting).model_dump(),
        context_comment=meeting.context_comment,
        original_text=meeting.original_text,
        edited_text=meeting.edited_text,
        detected_type=meeting.detected_type,
        detection_confidence=meeting.detection_confidence,
        detection_explanation=meeting.detection_explanation,
        confirmed_type=meeting.confirmed_type,
        result=json.loads(result.current_json) if result else None,
        initial_result=json.loads(result.initial_json) if result else None,
        result_version=result.version if result else None,
    )
