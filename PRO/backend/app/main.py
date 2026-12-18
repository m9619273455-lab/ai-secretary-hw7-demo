from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from functools import partial
from io import BytesIO
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from urllib.parse import quote
from uuid import uuid4

from fastapi import BackgroundTasks, Cookie, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .ai import AIConfigurationError, AIProcessingError, AIProvider, OpenAIProvider, TYPE_LABELS, build_provider, video_actions_with_evidence
from .audio import audio_content_type, save_audio
from .config import Settings, get_settings
from .database import Base, create_db_engine, create_session_factory
from .demo_ai import DemoProvider, validate_context, validate_summary
from .demo_budget import (
    CONTROL_ERROR, DETECT, STAGE_MAX, SUMMARY, TABLES as DEMO_TABLES, TRANSCRIBE, VIDEO_PLAN,
    DemoBudget, DemoDenied, active_operation,
)
from .demo_http import DemoHTTP
from .exporters import build_docx, build_pdf, safe_export_filename
from .files import content_type_for, save_and_extract
from .models import AnalysisResult, CloudJob, LoginSession, Meeting, User, VideoFingerprint, as_utc, utcnow
from .schemas import (
    LoginRequest,
    MeetingCreate,
    MeetingDetail,
    MeetingSummary,
    MeetingTextUpdate,
    MeetingType,
    RegisterRequest,
    ResultUpdate,
    TypeConfirmation,
    TypeDetectionResponse,
    UserResponse,
    VideoImportRequest,
    VideoMeetingOptions,
)
from .security import create_session_token, hash_password, hash_session_token, verify_password
from .serializers import detail, effective_type, summary
from .video import SavedVideo, save_video_audio
from .yandex_disk import download_public_video

if TYPE_CHECKING:
    from .cloud import CloudRuntime

COOKIE_NAME = "ai_secretary_session"
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, ai_provider: AIProvider | None = None, *,
               cloud: CloudRuntime | None = None, initialize: bool = True,
               demo_key: str | None = None, demo_client=None) -> FastAPI:
    settings = settings or get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(settings)
    if settings.public_demo and cloud is None:
        raise RuntimeError("The public demonstration requires isolated cloud storage and queue")
    if initialize:
        tables = [table for table in Base.metadata.sorted_tables
                  if (cloud or table is not CloudJob.__table__) and (settings.public_demo or table not in DEMO_TABLES)]
        Base.metadata.create_all(engine, tables=tables)
    session_factory = create_session_factory(engine)
    if initialize:
        _backfill_meeting_dates(session_factory)

    app = FastAPI(title="AI-секретарь встреч", version="1.0.0",
                  **({"openapi_url": None, "docs_url": None, "redoc_url": None} if settings.public_demo else {}))
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.ai_provider = ai_provider
    app.state.cloud = cloud
    demo = DemoBudget(session_factory) if settings.public_demo else None
    app.state.demo = demo
    if demo:
        app.state.ai_provider = DemoProvider(demo, key=demo_key, client=demo_client)
        app.add_middleware(DemoHTTP, budget=demo, hosted=settings.session_cookie_secure)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def current_user(
        session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
        db: Session = Depends(get_db),
    ) -> User:
        if not session_token:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется вход")
        token_hash = hash_session_token(session_token)
        login_session = db.scalar(
            select(LoginSession).where(
                LoginSession.token_hash == token_hash,
                LoginSession.is_active.is_(True),
            )
        )
        now = datetime.now(timezone.utc)
        if not login_session or as_utc(login_session.expires_at) <= now:
            if login_session:
                login_session.is_active = False
                db.commit()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Сессия завершена. Войдите снова")
        user = db.get(User, login_session.user_id)
        if not user or not user.is_active:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется вход")
        # Expiration is enforced by expires_at. Do not write on every polling GET:
        # frequent status refreshes must not contend with the background analysis commit.
        return user

    def owned_meeting(meeting_id: int, user: User, db: Session, with_result: bool = True) -> Meeting:
        query = select(Meeting).where(Meeting.id == meeting_id, Meeting.owner_id == user.id)
        if with_result:
            query = query.options(selectinload(Meeting.result))
        meeting = db.scalar(query)
        if not meeting:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Встреча не найдена или недоступна")
        return meeting

    def provider() -> AIProvider:
        return app.state.ai_provider or build_provider(settings)

    def check_demo(stages):
        if demo:
            if provider().client is None:
                raise DemoDenied(CONTROL_ERROR, 503)
            demo.check(stages)

    if demo:
        @app.exception_handler(DemoDenied)
        async def demo_denied(request, error):
            return JSONResponse({"detail": str(error)}, status_code=error.status,
                                headers={"Cache-Control": "no-store"})

        @app.exception_handler(RequestValidationError)
        async def demo_validation_error(request, error):
            return JSONResponse({"detail": "Проверьте поля формы. Одно или несколько значений не подходят"},
                                status_code=422, headers={"Cache-Control": "no-store"})

        @app.get("/api/demo")
        def demo_status(response: Response):
            response.headers["Cache-Control"] = "no-store"
            quota = demo.snapshot()
            enabled = provider().processing_mode() != "disabled"
            exhausted = (not quota["remaining"]
                         or quota["spent"] + quota["reserved"] + min(STAGE_MAX.values()) > quota["money_limit"])
            return {"limit": quota["limit"], "remaining": quota["remaining"],
                    "status": "paused" if not enabled else "exhausted" if exhausted else "available"}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/video/processing-mode")
    def video_processing_mode(response: Response):
        response.headers["Cache-Control"] = "no-store"
        provider = app.state.ai_provider
        if provider is None:
            return {"mode": "disabled"}
        mode = getattr(provider, "processing_mode", None)
        return {"mode": mode() if callable(mode) else "live" if isinstance(provider, OpenAIProvider) else "offline",
                **({"upload": "blob"} if cloud else {})}

    @app.post("/api/auth/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
    def register(payload: RegisterRequest, response: Response, db: Session = Depends(get_db)):
        email = str(payload.email).lower()
        exists = db.scalar(select(User).where(func.lower(User.email) == email))
        if exists:
            raise HTTPException(status.HTTP_409_CONFLICT, "Пользователь с таким email уже зарегистрирован")
        user = User(name=payload.name, email=email, password_hash=hash_password(payload.password))
        db.add(user)
        db.flush()
        token = _create_login_session(db, user, settings)
        db.commit()
        _set_cookie(response, token, settings)
        return user

    @app.post("/api/auth/login", response_model=UserResponse)
    def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
        user = db.scalar(select(User).where(func.lower(User.email) == str(payload.email).lower()))
        if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный email или пароль")
        user.last_login_at = utcnow()
        token = _create_login_session(db, user, settings)
        db.commit()
        _set_cookie(response, token, settings)
        return user

    @app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
    def logout(
        response: Response,
        session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
        db: Session = Depends(get_db),
    ):
        if session_token:
            login_session = db.scalar(
                select(LoginSession).where(LoginSession.token_hash == hash_session_token(session_token))
            )
            if login_session:
                login_session.is_active = False
                db.commit()
        response.delete_cookie(COOKIE_NAME, path="/")

    @app.get("/api/auth/me", response_model=UserResponse)
    def me(user: User = Depends(current_user)):
        return user

    @app.get("/api/meetings", response_model=list[MeetingSummary])
    def list_meetings(
        q: str | None = None,
        meeting_type: str | None = None,
        meeting_status: str | None = None,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        query = select(Meeting).where(Meeting.owner_id == user.id).order_by(Meeting.updated_at.desc())
        if q:
            query = query.where(Meeting.title.ilike(f"%{q.strip()}%"))
        if meeting_type:
            query = query.where(
                or_(Meeting.selected_type == meeting_type, Meeting.confirmed_type == meeting_type, Meeting.detected_type == meeting_type)
            )
        if meeting_status:
            query = query.where(Meeting.status == meeting_status)
        return [summary(item) for item in db.scalars(query).all()]

    @app.post("/api/meetings", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
    def create_text_meeting(
        payload: MeetingCreate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if demo:
            validate_summary(payload.text, payload.context_comment)
        if len(payload.text) > settings.max_text_chars:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Текст превышает допустимый лимит")
        meeting = Meeting(
            owner_id=user.id,
            title=payload.title or "Без названия",
            meeting_date=payload.meeting_date,
            selected_type=payload.selected_type,
            source_type="text",
            context_comment=(payload.context_comment or "").strip() or None,
            original_text=payload.text,
            edited_text=payload.text,
            status="material_uploaded",
        )
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        return detail(meeting)

    @app.post("/api/meetings/upload", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
    async def upload_document(
        file: Annotated[UploadFile, File()],
        title: Annotated[str | None, Form()] = None,
        meeting_date: Annotated[str | None, Form()] = None,
        selected_type: Annotated[str, Form()] = "automatic",
        context_comment: Annotated[str | None, Form()] = None,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if selected_type not in {"automatic", "work_planning", "interview", "universal"}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестный тип встречи")
        parsed_date = None
        if meeting_date:
            try:
                parsed_date = datetime.strptime(meeting_date, "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Некорректная дата") from exc
        original_name, stored_name, text = await save_and_extract(file, settings)
        meeting = Meeting(
            owner_id=user.id,
            title=(title or "").strip() or Path(original_name).stem[:240] or "Без названия",
            meeting_date=parsed_date,
            selected_type=selected_type,
            source_type="document",
            context_comment=(context_comment or "").strip() or None,
            original_filename=original_name,
            stored_filename=stored_name,
            original_text=text,
            edited_text=text,
            status="material_uploaded",
        )
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        return detail(meeting)

    @app.post("/api/meetings/upload-audio", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
    async def upload_audio_meeting(
        background_tasks: BackgroundTasks,
        file: Annotated[UploadFile, File()],
        title: Annotated[str | None, Form()] = None,
        meeting_date: Annotated[str | None, Form()] = None,
        selected_type: Annotated[str, Form()] = "automatic",
        context_comment: Annotated[str | None, Form()] = None,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if selected_type not in {"automatic", "work_planning", "interview", "universal"}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестный тип встречи")
        parsed_date = None
        if meeting_date:
            try:
                parsed_date = datetime.strptime(meeting_date, "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Некорректная дата") from exc
        original_name, stored_name, duration = await save_audio(file, settings)
        meeting = Meeting(
            owner_id=user.id,
            title=(title or "").strip() or Path(original_name).stem[:240] or "Без названия",
            meeting_date=parsed_date,
            selected_type=selected_type,
            source_type="audio",
            context_comment=(context_comment or "").strip() or None,
            original_filename=original_name,
            stored_filename=stored_name,
            audio_duration_seconds=duration,
            original_text="",
            edited_text="",
            status="material_uploaded",
        )
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        background_tasks.add_task(_run_transcription, app, meeting.id)
        return detail(meeting)

    def check_duplicate_video(db: Session, owner_id: int, sha256: str) -> None:
        if db.get(VideoFingerprint, (owner_id, sha256)) is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Это видео уже есть в «Моих встречах». Откройте сохранённую встречу, чтобы проверить её состояние",
            )

    def create_video_meeting(
        video: SavedVideo, options: VideoMeetingOptions, owner_id: int, db: Session, background_tasks: BackgroundTasks,
        *, origin: str,
    ):
        committed = False
        try:
            meeting = Meeting(
                owner_id=owner_id,
                title=(options.title or "").strip() or Path(video.original_name).stem[:240] or "Без названия",
                meeting_date=options.meeting_date,
                selected_type=options.selected_type,
                source_type="video",
                source_origin=origin,
                context_comment=(options.context_comment or "").strip() or None,
                original_filename=video.original_name,
                stored_filename=video.stored_name,
                audio_duration_seconds=video.duration,
                original_text="",
                edited_text="",
                status="transcribing",
            )
            db.add(meeting)
            db.flush()
            db.add(VideoFingerprint(owner_id=owner_id, sha256=video.sha256, meeting_id=meeting.id))
            db.commit()
            committed = True
        except IntegrityError:
            db.rollback()
            check_duplicate_video(db, owner_id, video.sha256)
            raise
        finally:
            if not committed:
                (settings.storage_dir / video.stored_name).unlink(missing_ok=True)
        background_tasks.add_task(_run_transcription, app, meeting.id)
        return detail(meeting)

    @app.post("/api/meetings/upload-video", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
    def upload_video_meeting(
        background_tasks: BackgroundTasks,
        file: Annotated[list[UploadFile], File()],
        title: Annotated[str | None, Form(max_length=240)] = None,
        meeting_date: Annotated[date | None, Form()] = None,
        selected_type: Annotated[MeetingType, Form()] = "automatic",
        context_comment: Annotated[str | None, Form(max_length=3000)] = None,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        if len(file) != 1:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Выберите один видеофайл")
        upload = file[0]
        options = VideoMeetingOptions(title=title, meeting_date=meeting_date, selected_type=selected_type,
                                      context_comment=context_comment)
        chunks = iter(lambda: upload.file.read(1024 * 1024), b"")
        video = save_video_audio(upload.filename, upload.size, chunks, settings,
                                 check_duplicate=partial(check_duplicate_video, db, user.id))
        return create_video_meeting(video, options, user.id, db, background_tasks, origin="local_file")

    @app.post("/api/meetings/import-video", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
    def import_video_meeting(
        options: VideoImportRequest,
        background_tasks: BackgroundTasks,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        with download_public_video(options.url, settings.max_video_bytes) as (name, size, chunks):
            video = save_video_audio(name, size, chunks, settings,
                                     check_duplicate=partial(check_duplicate_video, db, user.id))
        return create_video_meeting(video, options, user.id, db, background_tasks, origin="yandex_disk")

    @app.get("/api/meetings/{meeting_id}", response_model=MeetingDetail)
    def get_meeting(meeting_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
        meeting = owned_meeting(meeting_id, user, db)
        if cloud:
            cloud.reconcile_meeting(db, meeting.id)
        return detail(meeting)

    @app.patch("/api/meetings/{meeting_id}/text", response_model=MeetingDetail)
    def update_text(
        meeting_id: int,
        payload: MeetingTextUpdate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        _require_text_material(meeting)
        if demo and meeting.status in {"analyzing", "transcribing"}:
            raise HTTPException(409, "Дождитесь окончания обработки")
        meeting.edited_text = payload.text.strip()
        if payload.selected_type:
            meeting.selected_type = payload.selected_type
            if payload.selected_type != "automatic":
                meeting.confirmed_type = payload.selected_type
        meeting.status = "material_uploaded"
        meeting.error_message = None
        db.commit()
        db.refresh(meeting)
        return detail(meeting)

    @app.post("/api/meetings/{meeting_id}/detect-type", response_model=TypeDetectionResponse)
    def detect_meeting_type(
        meeting_id: int,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        _require_text_material(meeting)
        if demo and meeting.status in {"analyzing", "transcribing"}:
            raise HTTPException(409, "Дождитесь окончания обработки")
        if meeting.selected_type != "automatic":
            return TypeDetectionResponse(
                meeting_type=meeting.selected_type,
                confidence="high",
                explanation="Тип выбран пользователем",
                requires_confirmation=False,
            )
        try:
            if demo:
                check_demo((DETECT,))
                validate_context(meeting.context_comment)
                if not meeting.edited_text.strip():
                    raise DemoDenied("Добавьте текст встречи")
                operation = str(uuid4())
                demo.reserve(operation, (DETECT,))
                scope = active_operation.set(operation)
                try:
                    detection = provider().detect_type(meeting.edited_text, meeting.context_comment)
                finally:
                    active_operation.reset(scope)
                    demo.close(operation)
            else:
                detection = provider().detect_type(meeting.edited_text, meeting.context_comment)
        except DemoDenied:
            raise
        except (AIConfigurationError, AIProcessingError) as exc:
            meeting.status = "processing_error"
            meeting.error_message = str(exc)
            db.commit()
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        meeting.detected_type = detection.meeting_type
        meeting.detection_confidence = detection.confidence
        meeting.detection_explanation = detection.explanation
        meeting.confirmed_type = detection.meeting_type if detection.confidence == "high" else None
        meeting.status = "material_uploaded"
        meeting.error_message = None
        db.commit()
        return TypeDetectionResponse(
            **detection.model_dump(),
            requires_confirmation=detection.confidence in {"medium", "low"},
        )

    @app.patch("/api/meetings/{meeting_id}/confirm-type", response_model=MeetingDetail)
    def confirm_meeting_type(
        meeting_id: int,
        payload: TypeConfirmation,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        if demo and meeting.status in {"analyzing", "transcribing"}:
            raise HTTPException(409, "Дождитесь окончания обработки")
        meeting.confirmed_type = payload.meeting_type
        meeting.error_message = None
        db.commit()
        db.refresh(meeting)
        return detail(meeting)

    @app.post("/api/meetings/{meeting_id}/analyze", response_model=MeetingDetail, status_code=status.HTTP_202_ACCEPTED)
    def start_analysis(
        meeting_id: int,
        background_tasks: BackgroundTasks,
        confirm_replace: bool = False,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        is_video = meeting.source_type == "video"
        if is_video and (meeting.status == "transcribing" or not meeting.edited_text.strip()):
            raise HTTPException(status.HTTP_409_CONFLICT, "Сначала дождитесь сохранения расшифровки видео")
        if meeting.status == "analyzing" or demo and meeting.status == "transcribing":
            raise HTTPException(status.HTTP_409_CONFLICT, "Операция уже запущена")
        if meeting.result and not confirm_replace:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Результат уже существует. Подтвердите повторный анализ: он заменит текущие ручные изменения",
            )
        chosen_type = effective_type(meeting)
        if not demo and not is_video and not chosen_type:
            message = "Сначала определите и подтвердите тип встречи"
            raise HTTPException(status.HTTP_409_CONFLICT, message)
        if not is_video and meeting.selected_type == "automatic" and meeting.detection_confidence in {"medium", "low"} and not meeting.confirmed_type:
            raise HTTPException(status.HTTP_409_CONFLICT, "Подтвердите тип встречи перед анализом")
        if demo:
            validate_summary(meeting.edited_text, meeting.context_comment, chosen_type)
            check_demo((SUMMARY,) if chosen_type else (DETECT, SUMMARY))
        if cloud:
            _claim_video_processing(db, meeting, "analyzing", commit=False)
            cloud.schedule(db, meeting, "analyze", chosen_type)
        else:
            _claim_video_processing(db, meeting, "analyzing")
            background_tasks.add_task(_run_analysis, app, meeting.id, chosen_type)
        db.refresh(meeting)
        return detail(meeting)

    @app.put("/api/meetings/{meeting_id}/result", response_model=MeetingDetail)
    def update_result(
        meeting_id: int,
        payload: ResultUpdate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        if not meeting.result:
            raise HTTPException(status.HTTP_409_CONFLICT, "Результат ещё не сформирован")
        if demo:
            # Serialize mutations with analysis admission so a queued rerun cannot erase a concurrent edit.
            if meeting.status in {"analyzing", "transcribing"}:
                raise HTTPException(409, "Дождитесь окончания обработки")
            current = db.execute(
                update(Meeting).where(Meeting.id == meeting.id, Meeting.status == meeting.status,
                                      Meeting.updated_at == meeting.updated_at)
                .values(updated_at=utcnow()).execution_options(synchronize_session=False)
            )
            if current.rowcount != 1:
                raise HTTPException(409, "Встреча изменилась. Обновите карточку перед редактированием")
        _validate_editable_result(payload.result)
        raw_date = payload.result.get("meeting_date")
        if raw_date in (None, ""):
            meeting.meeting_date = None
        else:
            try:
                meeting.meeting_date = datetime.strptime(str(raw_date), "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Некорректная дата встречи") from exc
        if payload.result.get("title"):
            meeting.title = str(payload.result["title"])[:240]
        meeting.result.current_json = json.dumps(payload.result, ensure_ascii=False)
        meeting.result.version += 1
        meeting.result.manually_edited_at = utcnow()
        meeting.updated_at = utcnow()
        db.commit()
        db.refresh(meeting)
        return detail(meeting)

    @app.get("/api/meetings/{meeting_id}/export")
    def export_meeting(
        meeting_id: int,
        export_format: Annotated[str, Query(alias="format")] = "pdf",
        include_source: bool = False,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db)
        if not meeting.result or not demo and meeting.status != "result_ready":
            raise HTTPException(status.HTTP_409_CONFLICT, "Экспорт доступен после завершения анализа")
        if export_format not in {"pdf", "docx"}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Доступны форматы PDF и DOCX")
        try:
            saved_result = json.loads(meeting.result.current_json)
            content = build_pdf(meeting, saved_result, include_source) if export_format == "pdf" else build_docx(meeting, saved_result, include_source)
        except (ValueError, TypeError, json.JSONDecodeError, RuntimeError) as exc:
            logger.warning("Meeting %s export failed: %s", meeting_id, type(exc).__name__)
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Не удалось подготовить документ. Попробуйте ещё раз") from exc
        filename = safe_export_filename(meeting.title, meeting.meeting_date, export_format)
        media_type = "application/pdf" if export_format == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        disposition = f"attachment; filename={filename}; filename*=UTF-8''{quote(filename)}"
        return StreamingResponse(
            BytesIO(content),
            media_type=media_type,
            headers={"Content-Disposition": disposition, "Cache-Control": "no-store"},
        )

    @app.get("/api/meetings/{meeting_id}/source")
    def download_source(
        meeting_id: int,
        inline: bool = False,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db, with_result=False)
        if not meeting.stored_filename or not meeting.original_filename:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "У встречи нет исходного файла")
        filename = meeting.original_filename
        media_type = content_type_for(filename)
        if meeting.source_type == "video" or demo and meeting.source_type == "audio":
            filename = Path(filename).with_suffix(".wav").name
            media_type = audio_content_type(filename)
        if cloud:
            if demo:
                demo.traffic("source-global", 1, 180, 86400)
                bytes_maximum = settings.max_document_bytes if meeting.source_type == "document" else 9_604_096
                demo.traffic("source-bytes", bytes_maximum, 2_000_000_000, 30 * 86400)
            return cloud.source(meeting.stored_filename, filename, media_type,
                                inline and (not demo or meeting.source_type in {"audio", "video"}))
        path = settings.storage_dir / meeting.stored_filename
        if not path.is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Исходный файл не найден")
        return FileResponse(
            path,
            media_type=media_type,
            filename=filename,
            content_disposition_type="inline" if inline else "attachment",
        )

    @app.post("/api/meetings/{meeting_id}/transcribe", response_model=MeetingDetail, status_code=status.HTTP_202_ACCEPTED)
    def retry_transcription(
        meeting_id: int,
        background_tasks: BackgroundTasks,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ):
        meeting = owned_meeting(meeting_id, user, db, with_result=False)
        if meeting.source_type not in {"audio", "video"}:
            raise HTTPException(status.HTTP_409_CONFLICT, "У встречи нет аудиоматериала")
        if meeting.status == "transcribing":
            raise HTTPException(status.HTTP_409_CONFLICT, "Операция уже запущена")
        if meeting.source_type == "video":
            if meeting.original_text or meeting.status == "analyzing":
                raise HTTPException(status.HTTP_409_CONFLICT, "Расшифровка видео уже сохранена. Повторите анализ")
        if demo:
            if meeting.status == "analyzing":
                raise HTTPException(409, "Дождитесь окончания обработки")
            check_demo(VIDEO_PLAN if meeting.source_type == "video" else (TRANSCRIBE,))
        _claim_video_processing(db, meeting, "transcribing", commit=cloud is None)
        if cloud:
            cloud.schedule(db, meeting, "transcribe", None)
        else:
            background_tasks.add_task(_run_transcription, app, meeting.id)
        db.refresh(meeting)
        return detail(meeting)

    if cloud:
        cloud.mount(app, get_db, current_user)
    return app


def _require_text_material(meeting: Meeting) -> None:
    if meeting.source_type == "video":
        raise HTTPException(status.HTTP_409_CONFLICT, "Расшифровка и тип встречи для видео обрабатываются автоматически")


def _claim_video_processing(db: Session, meeting: Meeting, stage: str, *, commit: bool = True) -> None:
    changed = db.execute(
        update(Meeting)
        .where(Meeting.id == meeting.id, Meeting.status == meeting.status, Meeting.updated_at == meeting.updated_at)
        .values(status=stage, error_message=None)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "Состояние встречи изменилось. Обновите карточку")
    if commit:
        db.commit()


def _backfill_meeting_dates(session_factory) -> None:
    """Repair dates saved in result JSON before result dates were synced to Meeting."""
    with session_factory() as db:
        changed = False
        for meeting in db.scalars(select(Meeting).options(selectinload(Meeting.result))).all():
            if meeting.meeting_date is not None or not meeting.result:
                continue
            try:
                raw_date = json.loads(meeting.result.current_json).get("meeting_date")
                if raw_date:
                    meeting.meeting_date = datetime.strptime(str(raw_date), "%Y-%m-%d").date()
                    changed = True
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
        if changed:
            db.commit()


def _set_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.session_days * 24 * 60 * 60,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )


def _create_login_session(db: Session, user: User, settings: Settings) -> str:
    token = create_session_token()
    now = datetime.now(timezone.utc)
    db.add(
        LoginSession(
            token_hash=hash_session_token(token),
            user_id=user.id,
            created_at=now,
            expires_at=now + timedelta(days=settings.session_days),
            last_activity_at=now,
        )
    )
    return token


def _processing_provider(app: FastAPI, meeting: Meeting) -> AIProvider:
    if app.state.ai_provider is not None:
        return app.state.ai_provider
    if meeting.source_type == "video":
        raise AIConfigurationError("Для видео требуется запустить офлайн-заглушку")
    return build_provider(app.state.settings)


def _run_analysis(app: FastAPI, meeting_id: int, chosen_type: str | None) -> None:
    db: Session = app.state.session_factory()
    try:
        meeting = db.scalar(select(Meeting).where(Meeting.id == meeting_id).options(selectinload(Meeting.result)))
        if not meeting:
            return
        provider = _processing_provider(app, meeting)
        if chosen_type is None:
            detection = provider.detect_type(meeting.edited_text, meeting.context_comment)
            if detection.meeting_type not in TYPE_LABELS:
                raise AIProcessingError("Не удалось определить тип встречи")
            chosen_type = detection.meeting_type
            meeting.detected_type = chosen_type
            meeting.detection_confidence = detection.confidence
            meeting.detection_explanation = detection.explanation
        payload = provider.analyze(meeting.edited_text, chosen_type, meeting.context_comment)
        _validate_editable_result(payload)
        if meeting.source_type == "video":
            if not isinstance(payload["summary"], str) or not payload["summary"].strip():
                raise AIProcessingError("Анализ вернул пустое краткое содержание")
            payload = {**payload, "action_items": video_actions_with_evidence(meeting.edited_text, payload["action_items"])}
        serialized = json.dumps(payload, ensure_ascii=False)
        if meeting.result:
            meeting.result.initial_json = serialized
            meeting.result.current_json = serialized
            meeting.result.version += 1
            meeting.result.analyzed_at = utcnow()
            meeting.result.manually_edited_at = None
        else:
            meeting.result = AnalysisResult(initial_json=serialized, current_json=serialized)
        if meeting.title == "Без названия" and payload.get("title"):
            meeting.title = str(payload["title"])[:240]
        meeting.status = "result_ready"
        meeting.error_message = None
        db.commit()
    except (AIConfigurationError, AIProcessingError, ValueError) as exc:
        db.rollback()
        meeting = db.get(Meeting, meeting_id)
        if meeting:
            meeting.status = ("result_ready" if app.state.demo and meeting.result else
                              "analysis_error" if meeting.source_type == "video" else "processing_error")
            meeting.error_message = str(exc)
            db.commit()
        logger.warning("Meeting %s analysis failed: %s", meeting_id, exc)
    except Exception as exc:
        db.rollback()
        meeting = db.get(Meeting, meeting_id)
        if meeting:
            meeting.status = ("result_ready" if app.state.demo and meeting.result else
                              "analysis_error" if meeting.source_type == "video" else "processing_error")
            meeting.error_message = "Не удалось обработать встречу. Попробуйте ещё раз"
            db.commit()
        if app.state.demo:
            logger.warning("Meeting %s analysis failed (%s)", meeting_id, type(exc).__name__)
        else:
            logger.exception("Unexpected error while analyzing meeting %s", meeting_id)
    finally:
        db.close()


def _run_transcription(app: FastAPI, meeting_id: int, *, continue_video: bool = True) -> None:
    db: Session = app.state.session_factory()
    analyze_video = False
    chosen_type = None
    try:
        meeting = db.get(Meeting, meeting_id)
        if not meeting or meeting.source_type not in {"audio", "video"}:
            return
        meeting.status = "transcribing"
        meeting.error_message = None
        db.commit()
        provider = _processing_provider(app, meeting)
        transcribe = getattr(provider, "transcribe", None)
        if not callable(transcribe):
            raise AIProcessingError("Провайдер расшифровки не настроен")
        cloud = app.state.cloud
        name = meeting.stored_filename or ""
        source = cloud.media.local_file(name) if cloud else nullcontext(app.state.settings.storage_dir / name)
        with source as path:
            if not path.is_file():
                raise AIProcessingError("Аудиофайл не найден в закрытом хранилище")
            text = transcribe(path, meeting.audio_duration_seconds or 0)
        if not text or len(text.strip()) < 20:
            raise AIProcessingError("В аудиозаписи не удалось обнаружить достаточно речи")
        meeting.original_text = text.strip()
        meeting.edited_text = text.strip()
        is_video = meeting.source_type == "video"
        meeting.status = "analyzing" if is_video else "transcription_ready"
        chosen_type = effective_type(meeting) if is_video else None
        meeting.error_message = None
        db.commit()
        analyze_video = is_video
    except (AIConfigurationError, AIProcessingError, ValueError) as exc:
        db.rollback()
        meeting = db.get(Meeting, meeting_id)
        if meeting:
            meeting.status = "transcription_error" if meeting.source_type == "video" else "processing_error"
            meeting.error_message = str(exc)
            db.commit()
        logger.warning("Meeting %s transcription failed: %s", meeting_id, exc)
    except Exception as exc:
        db.rollback()
        meeting = db.get(Meeting, meeting_id)
        if meeting:
            meeting.status = "transcription_error" if meeting.source_type == "video" else "processing_error"
            meeting.error_message = "Не удалось расшифровать аудио. Попробуйте ещё раз"
            db.commit()
        if app.state.demo:
            logger.warning("Meeting %s transcription failed (%s)", meeting_id, type(exc).__name__)
        else:
            logger.exception("Unexpected error while transcribing meeting %s", meeting_id)
    finally:
        db.close()
    if analyze_video and continue_video:
        _run_analysis(app, meeting_id, chosen_type)


def _validate_editable_result(payload: dict) -> None:
    required = {
        "meeting_type",
        "title",
        "participants",
        "summary",
        "topics",
        "decisions",
        "action_items",
        "open_questions",
        "next_steps",
        "warnings",
        "details",
    }
    if not isinstance(payload, dict) or not required.issubset(payload):
        raise ValueError("Результат имеет неверную структуру")
    for key in ("participants", "topics", "decisions", "action_items", "open_questions", "next_steps", "warnings"):
        if not isinstance(payload[key], list):
            raise ValueError(f"Поле {key} должно быть списком")
    allowed_statuses = {"not_started", "in_progress", "done", "cancelled"}
    for item in payload["action_items"]:
        if not isinstance(item, dict) or not item.get("text"):
            raise ValueError("Поручение должно содержать текст")
        if item.get("status", "not_started") not in allowed_statuses:
            raise ValueError("Неизвестный статус поручения")


def __getattr__(name: str):
    # Uvicorn loads app.main:app on demand. Importing the shared factory must not open the local database.
    if name != "app":
        raise AttributeError(name)
    instance = create_app()
    globals()["app"] = instance
    return instance
