from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal, Protocol
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .audio import audio_content_type, save_audio
from .demo_ai import validate_context, validate_summary
from .demo_budget import (
    CONTROL_ERROR, DETECT, SUMMARY, TRANSCRIBE, VIDEO_PLAN, DemoDenied, DemoUploadGrant, active_operation, plan_total,
)
from .files import content_type_for, save_and_extract
from .models import CloudJob, Meeting, VideoFingerprint, as_utc, utcnow
from .schemas import VideoImportRequest, VideoMeetingOptions
from .video import save_video_audio
from .yandex_disk import download_public_video, public_key


TOPIC = "hw7-07-preview"
CLOUD_PREFIX = "hw7-07"
TERMINAL = {"done", "failed"}
UPLOAD_CANCELLED = 499
UPLOAD_EXPIRED = "Срок загрузки истёк. Выберите файл и загрузите его снова."
LEGACY_FILE_ROUTES = {
    "/api/meetings/upload", "/api/meetings/upload-audio", "/api/meetings/upload-video", "/api/meetings/import-video",
}
KINDS = {
    ".mp4": ("video", "video/mp4"), ".webm": ("video", "video/webm"),
    ".wav": ("audio", "audio/wav"), ".m4a": ("audio", "audio/mp4"), ".mp3": ("audio", "audio/mpeg"),
    ".pdf": ("document", "application/pdf"),
    ".docx": ("document", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".txt": ("document", "text/plain"),
}
LOGGER = logging.getLogger(__name__)


class MediaStore(Protocol):
    def local_file(self, name: str) -> AbstractContextManager[Path]: ...
    def put(self, name: str, path: Path, media_type: str) -> None: ...
    def discard(self, name: str) -> None: ...


class DirectUpload(VideoMeetingOptions):
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=100_000_000, strict=True)
    kind: Literal["video", "audio", "document"]


class CloudRuntime:
    def __init__(self, media: MediaStore, send: Callable[[str], None], *,
                 prefix: str = CLOUD_PREFIX, allowed_videos: frozenset[str] | None = None):
        self.media = media
        self.send = send
        self.prefix = prefix
        self.allowed_videos = allowed_videos
        self.offline_lock = Lock()

    def mount(self, app, get_db, current_user):
        demo = app.state.demo

        @app.middleware("http")
        async def cloud_routes(request: Request, call_next):
            if request.url.path in LEGACY_FILE_ROUTES:
                return JSONResponse({"detail": "Для облачной загрузки используйте форму приложения"}, status_code=404)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        @app.post("/api/cloud/uploads", status_code=201)
        def reserve(data: DirectUpload, user=Depends(current_user), db=Depends(get_db)):
            if self.allowed_videos is not None and data.kind != "video":
                raise HTTPException(415, "Контрольный стенд принимает только видео")
            filename = Path(data.name.replace("\\", "/")).name
            suffix = Path(filename).suffix.lower()
            kind, media_type = KINDS.get(suffix, (None, None))
            if kind != data.kind:
                raise HTTPException(415, "Формат файла не поддерживается")
            limit = getattr(app.state.settings, f"max_{kind}_bytes")
            if data.size > limit:
                raise HTTPException(413, f"Файл превышает лимит {limit / 1_000_000:g} МБ")
            if demo:
                validate_context(data.context_comment)
            job = self.new_job(user.id, kind, {
                **data.model_dump(mode="json", exclude={"name", "size", "kind"}), "filename": filename,
            })
            job.pathname = f"{self.prefix}/in/{job.id}{suffix}"
            job.expected_size = data.size
            job.media_type = media_type
            job.state = "awaiting_upload"
            if demo:
                job.expires_at = utcnow() + timedelta(minutes=12)
            self.add_ingress(app, db, job, data.size)
            return {"id": job.id, "pathname": job.pathname, "media_type": media_type}

        if demo:
            @app.post("/api/cloud/uploads/{job_id}/cancel")
            def cancel(job_id: UUID, user=Depends(current_user), db=Depends(get_db)):
                now = utcnow()
                job = db.scalar(update(CloudJob).where(
                    CloudJob.id == str(job_id), CloudJob.owner_id == user.id,
                    CloudJob.state == "awaiting_upload", CloudJob.accepted_at.is_(None),
                    CloudJob.meeting_id.is_(None), CloudJob.pathname.is_not(None),
                ).values(state="failed", error_status=UPLOAD_CANCELLED,
                         error_message="Загрузка отменена. Файл можно отправить снова.").returning(CloudJob))
                if job is None:
                    job = db.get(CloudJob, str(job_id))
                    if job is None or job.owner_id != user.id:
                        raise HTTPException(404, "Задание не найдено")
                    if job.state == "failed" and job.error_status in (410, UPLOAD_CANCELLED):
                        return self.job_status(job)
                    raise HTTPException(409, "Файл уже принят. Проверьте статус в «Моих встречах».")
                if as_utc(job.expires_at) <= now:
                    job.error_status, job.error_message = 410, UPLOAD_EXPIRED
                # The token issuer locks the same job until the grant is committed.
                # Keep issued grants in the global storage count until expiry and cleanup.
                if db.get(DemoUploadGrant, job.id) is None and as_utc(job.expires_at) > now:
                    job.cleaned_at = now
                db.commit()
                return self.job_status(job)

        @app.post("/api/cloud/import-video", status_code=202)
        def submit(data: VideoImportRequest, user=Depends(current_user), db=Depends(get_db)):
            if demo:
                validate_context(data.context_comment)
            job = self.new_job(user.id, "video", {**data.model_dump(mode="json"), "url": public_key(data.url)})
            self.add_ingress(app, db, job, app.state.settings.max_video_bytes)
            if demo:
                job = db.get(CloudJob, job.id)
            self.publish(db, job)
            return self.job_status(job)

        @app.get("/api/cloud/jobs/{job_id}")
        def read(job_id: UUID, user=Depends(current_user), db=Depends(get_db)):
            job = db.get(CloudJob, str(job_id))
            if job is None or job.owner_id != user.id:
                raise HTTPException(404, "Задание не найдено")
            if job.state in {"awaiting_upload", "queued"} and not job.accepted_at and as_utc(job.expires_at) <= utcnow():
                raise HTTPException(410, "Срок загрузки истёк. Выберите файл ещё раз")
            self.publish(db, job)
            return self.job_status(job)

        @app.get("/api/cloud/jobs")
        def pending(user=Depends(current_user), db=Depends(get_db)):
            query = select(CloudJob).where(CloudJob.owner_id == user.id, CloudJob.meeting_id.is_(None))
            if not demo:
                query = query.where(CloudJob.state != "awaiting_upload")
            query = query.order_by(CloudJob.created_at.desc()).limit(30)
            jobs = list(db.scalars(query))
            for job in jobs:
                if demo and job.state in {"awaiting_upload", "queued"} and as_utc(job.expires_at) <= utcnow() and not job.accepted_at:
                    self.expire_job(demo, job.id)
                    db.refresh(job)
                    if job.state == "awaiting_upload":
                        continue
                elif as_utc(job.expires_at) <= utcnow() and job.state == "queued" and not job.accepted_at:
                    job.state, job.error_status = "failed", 410
                    job.error_message = "Срок задания истёк. Добавьте материал снова"
                    db.commit()
                self.publish(db, job)
            return [self.job_status(job) for job in jobs if job.meeting_id is None]

    def add_ingress(self, app, db, job, maximum_bytes):
        demo = app.state.demo
        if not demo:
            db.add(job)
            db.commit()
            return
        stages = VIDEO_PLAN if job.operation == "video" else (TRANSCRIBE,) if job.operation == "audio" else None
        now = utcnow()
        old_ids = list(db.scalars(select(CloudJob.id).outerjoin(DemoUploadGrant, DemoUploadGrant.job_id == CloudJob.id).where(
            CloudJob.pathname.is_not(None), CloudJob.cleaned_at.is_(None),
            or_(CloudJob.expires_at <= now, and_(CloudJob.state.in_(TERMINAL),
                or_(DemoUploadGrant.expires_at.is_(None), DemoUploadGrant.expires_at <= now))),
        ).limit(2)))
        for old_id in old_ids:
            self.expire_job(demo, old_id)
        with demo.control() as (admission, quota):
            if stages:
                if app.state.ai_provider.client is None:
                    raise DemoDenied(CONTROL_ERROR, 503)
                demo._require(quota, plan_total(stages))
            occupied = (
                CloudJob.operation.in_(("video", "audio", "document")),
                or_(CloudJob.pathname.is_not(None) & CloudJob.cleaned_at.is_(None),
                    CloudJob.state.in_(("queued", "running")) & (CloudJob.expires_at > now)),
            )
            count = admission.scalar(select(func.count()).select_from(CloudJob).where(*occupied))
            owner_busy = admission.scalar(select(CloudJob.id).where(
                *occupied, CloudJob.owner_id == job.owner_id,
                CloudJob.state != "done",
                or_(CloudJob.error_status.is_(None), CloudJob.error_status != UPLOAD_CANCELLED),
            ).limit(1))
            if owner_busy:
                raise DemoDenied("Дождитесь окончания текущей загрузки. Затем добавьте файл ещё раз", 429)
            if count >= 2:
                raise DemoDenied("Места для загрузки заняты. Дождитесь завершения или очистки предыдущих загрузок.", 429)
            demo.record_traffic(admission, f"upload:{job.owner_id}", 1, 8, 86400)
            demo.record_traffic(admission, "input-bytes", maximum_bytes, 1_500_000_000, 30 * 86400)
            admission.add(job)

    def new_job(self, owner_id: int, operation: str, payload: dict) -> CloudJob:
        return CloudJob(id=str(uuid4()), owner_id=owner_id, operation=operation, payload=payload,
                        state="queued", expires_at=utcnow() + timedelta(hours=1))

    def schedule(self, db: Session, meeting: Meeting, operation: str, meeting_type: str | None):
        job = self.new_job(meeting.owner_id, operation, {"meeting_type": meeting_type})
        job.meeting_id = meeting.id
        db.add(job)
        db.commit()
        self.publish(db, job)

    def publish(self, db: Session, job: CloudJob):
        if job.state != "queued" or job.accepted_at:
            return
        try:
            self.send(job.id)
        except Exception:
            # Keep the job recoverable. Job/meeting polling can retry a publish, and a Blob callback returns 503.
            LOGGER.warning("Preview queue publish failed for job %s", job.id)
            return
        db.execute(update(CloudJob).where(CloudJob.id == job.id, CloudJob.accepted_at.is_(None))
                   .values(accepted_at=utcnow()))
        db.commit()
        db.refresh(job)

    def reconcile_meeting(self, db: Session, meeting_id: int):
        for job in db.scalars(select(CloudJob).where(CloudJob.meeting_id == meeting_id,
                                                    CloudJob.state == "queued", CloudJob.accepted_at.is_(None))):
            self.publish(db, job)

    @staticmethod
    def job_status(job: CloudJob) -> dict:
        return {"id": job.id, "state": job.state, "accepted": job.accepted_at is not None,
                "meeting_id": job.meeting_id, "error": job.error_message, "error_status": job.error_status,
                "filename": job.payload.get("filename"), "title": job.payload.get("title"),
                "origin": "yandex_disk" if job.payload.get("url") else "local_file",
                "created_at": as_utc(job.created_at), "expires_at": as_utc(job.expires_at)}

    def source(self, name: str, filename: str, media_type: str, inline: bool):
        material = self.media.local_file(name)
        try:
            path = material.__enter__()
        except FileNotFoundError:
            raise HTTPException(404, "Исходный файл не найден") from None
        return FileResponse(path, filename=filename, media_type=media_type,
                            content_disposition_type="inline" if inline else "attachment",
                            background=BackgroundTask(material.__exit__, None, None, None))

    @contextmanager
    def delivery_lock(self, db: Session, job_id: str) -> Iterator[bool]:
        if db.get_bind().dialect.name != "postgresql":
            acquired = self.offline_lock.acquire(blocking=False)
            try:
                yield acquired
            finally:
                if acquired:
                    self.offline_lock.release()
            return
        # The lock survives commits in the worker's separate ORM sessions.
        with db.get_bind().begin() as connection:
            locked = connection.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                                       {"key": f"{self.prefix}:job:{job_id}"})
            yield bool(locked)

    def consume(self, app: FastAPI, job_id: str, *, last_attempt: bool = False) -> bool:
        from .main import _run_analysis, _run_transcription

        demo = app.state.demo
        with app.state.session_factory() as db, self.delivery_lock(db, job_id) as locked:
            if not locked:
                return False
            job = db.get(CloudJob, job_id)
            if not job or job.state == "awaiting_upload":
                return True
            if demo and job.error_status == UPLOAD_CANCELLED:
                return True
            if job.state not in TERMINAL:
                try:
                    if as_utc(job.expires_at) <= utcnow():
                        raise HTTPException(410, "Срок задания истёк. Добавьте материал снова")
                    if job.accepted_at is None:
                        job.accepted_at = utcnow()
                    job.state = "running"
                    db.commit()
                    if job.meeting_id is None:
                        self.ingest(app, db, job)
                        if demo and job.operation in {"video", "audio"}:
                            self.clean_source(db, job, demo=True)
                            if last_attempt:
                                raise HTTPException(503, "Не удалось запустить следующую стадию обработки")
                            return False
                    meeting = db.get(Meeting, job.meeting_id)
                    if demo:
                        phase_completed = self.process_demo(app, job, meeting, db)
                        if not phase_completed:
                            if last_attempt:
                                raise HTTPException(503, "Не удалось запустить следующую стадию обработки")
                            return False
                    elif job.operation == "analyze" and meeting.status == "analyzing":
                        _run_analysis(app, job.meeting_id, job.payload.get("meeting_type"))
                    elif job.operation == "video" and meeting.status == "analyzing":
                        # A prior delivery committed the transcript before exiting.
                        from .serializers import effective_type
                        _run_analysis(app, meeting.id, effective_type(meeting))
                    elif meeting.status == "transcribing" and job.operation in {"video", "audio", "transcribe"}:
                        _run_transcription(app, job.meeting_id)
                    job.state = "done"
                except DemoDenied as error:
                    db.rollback()
                    job.state, job.error_status, job.error_message = "failed", error.status, str(error)
                    self.fail_demo_meeting(db, job)
                except HTTPException as error:
                    db.rollback()
                    job.state, job.error_status, job.error_message = "failed", error.status_code, error.detail
                    if demo:
                        self.fail_demo_meeting(db, job)
                except Exception:
                    db.rollback()
                    LOGGER.warning("Preview worker infrastructure error for job %s", job.id)
                    if not last_attempt:
                        raise
                    job.state, job.error_status = "failed", 503
                    job.error_message = "Обработка временно недоступна"
                    if demo:
                        self.fail_demo_meeting(db, job)
                db.commit()
            if demo and job.operation != "document":
                demo.close(job.id)
            self.clean_source(db, job, demo=bool(demo))
            return True

    def clean_source(self, db, job, *, demo=False):
        if job.cleaned_at is not None:
            return
        if demo and job.pathname:
            grant = db.get(DemoUploadGrant, job.id)
            if grant and as_utc(grant.expires_at) > utcnow():
                # Deleting the input while a token is live would make the pathname writable again.
                return
        if demo and job.state == "failed" and job.meeting_id is None:
            suffix = (".wav" if job.operation in {"video", "audio"} else Path(job.pathname or "").suffix)
            if suffix:
                self.media.discard(f"{self.prefix}/media/{job.id}{suffix}")
        if job.pathname:
            self.media.discard(job.pathname)
        if job.pathname or demo and job.state == "failed":
            job.cleaned_at = utcnow()
            db.commit()

    def expire_job(self, demo, job_id):
        with demo.sessions() as db, self.delivery_lock(db, job_id) as locked:
            if not locked:
                return
            job = db.get(CloudJob, job_id, with_for_update=True)
            if job is None or job.state not in TERMINAL and as_utc(job.expires_at) > utcnow():
                return
            if job.state not in TERMINAL:
                awaiting_file = job.state == "awaiting_upload"
                job.state, job.error_status = "failed", 410
                job.error_message = UPLOAD_EXPIRED if awaiting_file else "Срок обработки истёк. Добавьте материал снова"
                self.fail_demo_meeting(db, job)
                db.commit()
            self.clean_source(db, job, demo=True)
        demo.close(job_id)
    @staticmethod
    def fail_demo_meeting(db, job):
        meeting = db.get(Meeting, job.meeting_id) if job.meeting_id else None
        if meeting and meeting.status in {"transcribing", "analyzing"}:
            if meeting.result:
                meeting.status = "result_ready"
            elif meeting.source_type == "video":
                meeting.status = "analysis_error" if meeting.edited_text else "transcription_error"
            else:
                meeting.status = "processing_error"
            meeting.error_message = job.error_message

    @staticmethod
    def process_demo(app, job, meeting, db):
        from .main import _run_analysis, _run_transcription
        from .serializers import effective_type

        demo = app.state.demo
        if meeting.status not in {"transcribing", "analyzing"} or job.operation == "document":
            return True
        chosen = job.payload.get("meeting_type") if job.operation == "analyze" else effective_type(meeting)
        if meeting.status == "analyzing":
            validate_summary(meeting.edited_text, meeting.context_comment, chosen)
        if job.operation == "analyze":
            stages = (SUMMARY,) if chosen else (DETECT, SUMMARY)
        elif meeting.source_type == "video":
            stages = VIDEO_PLAN
        else:
            stages = (TRANSCRIBE,)
        # Release the reader transaction before taking the budget row lock or calling the provider.
        meeting_id, meeting_status = meeting.id, meeting.status
        db.commit()
        demo.reserve(job.id, stages)
        scope = active_operation.set(job.id)
        try:
            if meeting_status == "transcribing":
                _run_transcription(app, meeting_id, continue_video=False)
            else:
                _run_analysis(app, meeting_id, chosen)
        finally:
            active_operation.reset(scope)
        db.refresh(meeting)
        return not (meeting_status == "transcribing" and meeting.status == "analyzing")

    def ingest(self, app: FastAPI, db: Session, job: CloudJob):
        with TemporaryDirectory(prefix="hw7-pro-media-") as folder:
            settings = replace(app.state.settings, storage_dir=Path(folder))
            if job.payload.get("url"):
                with download_public_video(job.payload["url"], settings.max_video_bytes) as (name, size, chunks):
                    material = self.prepare_video(db, job, settings, name, size, chunks)
            else:
                with self.media.local_file(job.pathname) as original:
                    if original.stat().st_size != job.expected_size:
                        raise HTTPException(422, "Размер файла изменился при загрузке")
                    with original.open("rb") as stream:
                        name = job.payload["filename"]
                        if job.operation == "video":
                            material = self.prepare_video(db, job, settings, name, job.expected_size,
                                                          iter(lambda: stream.read(1024 * 1024), b""))
                        elif job.operation == "audio":
                            material = (*asyncio.run(save_audio(UploadFile(stream, filename=name), settings)), "", None)
                        else:
                            filename, stored, transcript = asyncio.run(save_and_extract(UploadFile(stream, filename=name), settings))
                            if settings.public_demo:
                                validate_summary(transcript, job.payload.get("context_comment"))
                            material = (filename, stored, None, transcript, None)
            name, local_name, duration, transcript, digest = material
            data = VideoMeetingOptions.model_validate(job.payload)
            remote_name = f"{self.prefix}/media/{job.id}{Path(local_name).suffix}"
            mime = audio_content_type(local_name) if job.operation in {"video", "audio"} else content_type_for(local_name)
            self.media.put(remote_name, settings.storage_dir / local_name, mime)
            meeting = Meeting(owner_id=job.owner_id, title=(data.title or "").strip() or Path(name).stem[:240],
                              selected_type=data.selected_type, meeting_date=data.meeting_date,
                              source_type=job.operation, source_origin="yandex_disk" if job.payload.get("url") else "local_file",
                              context_comment=(data.context_comment or "").strip() or None, original_filename=name,
                              stored_filename=remote_name, original_text=transcript, edited_text=transcript,
                              audio_duration_seconds=duration,
                              created_at=as_utc(job.created_at),
                              status="material_uploaded" if job.operation == "document" else "transcribing")
            db.add(meeting)
            db.flush()
            if digest:
                db.add(VideoFingerprint(owner_id=job.owner_id, sha256=digest, meeting_id=meeting.id))
            job.meeting_id = meeting.id
            db.commit()

    def prepare_video(self, db: Session, job: CloudJob, settings, name: str, size: int, chunks: Iterable[bytes]):
        def claim(checksum: str):
            if self.allowed_videos is not None and checksum not in self.allowed_videos:
                raise HTTPException(422, "Видео не входит в контрольный набор")
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                           {"key": f"{self.prefix}:owner:{job.owner_id}:{checksum}"})
            if db.get(VideoFingerprint, (job.owner_id, checksum)):
                raise HTTPException(409, "Это видео уже есть в «Моих встречах»")

        video = save_video_audio(name, size, chunks, settings, check_duplicate=claim)
        return video.original_name, video.stored_name, video.duration, "", video.sha256
