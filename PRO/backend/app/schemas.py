from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

MeetingType = Literal["automatic", "work_planning", "interview", "universal"]
ConcreteMeetingType = Literal["work_planning", "interview", "universal"]


class RegisterRequest(BaseModel):
    name: str
    email: EmailStr
    password: str
    password_repeat: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Введите имя")
        return value

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if len(value) < 8:
            raise ValueError("Пароль должен содержать минимум 8 символов")
        return value

    @model_validator(mode="after")
    def passwords_match(self):
        if self.password != self.password_repeat:
            raise ValueError("Пароли не совпадают")
        return self


class LoginRequest(BaseModel):
    email: EmailStr
    password: str

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    email: str
    created_at: datetime


class MeetingCreate(BaseModel):
    title: str | None = None
    meeting_date: date | None = None
    selected_type: MeetingType = "automatic"
    context_comment: str | None = Field(default=None, max_length=3000)
    text: str

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Введите текст встречи")
        if len(value) < 20:
            raise ValueError("Текст слишком короткий: добавьте не менее 20 символов")
        return value

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str | None) -> str | None:
        return value.strip() if value and value.strip() else None


class MeetingTextUpdate(BaseModel):
    text: str = Field(min_length=20, max_length=200_000)
    selected_type: MeetingType | None = None


class VideoMeetingOptions(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    meeting_date: date | None = None
    selected_type: MeetingType = "automatic"
    context_comment: str | None = Field(default=None, max_length=3000)


class VideoImportRequest(VideoMeetingOptions):
    url: str = Field(min_length=1, max_length=2048)


class TypeConfirmation(BaseModel):
    meeting_type: ConcreteMeetingType


class ResultUpdate(BaseModel):
    result: dict[str, Any]


class MeetingSummary(BaseModel):
    id: int
    title: str
    meeting_date: date | None
    original_filename: str | None
    selected_type: str
    effective_type: str | None
    source_type: str
    source_origin: str | None = None
    status: str
    created_at: datetime
    updated_at: datetime
    error_message: str | None
    audio_duration_seconds: int | None = None


class MeetingDetail(MeetingSummary):
    context_comment: str | None
    original_text: str
    edited_text: str
    detected_type: str | None
    detection_confidence: str | None
    detection_explanation: str | None
    confirmed_type: str | None
    result: dict[str, Any] | None
    initial_result: dict[str, Any] | None
    result_version: int | None


class TypeDetectionResponse(BaseModel):
    meeting_type: ConcreteMeetingType
    confidence: Literal["high", "medium", "low"]
    explanation: str
    requires_confirmation: bool
