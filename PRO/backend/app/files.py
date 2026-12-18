from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

from docx import Document
from fastapi import HTTPException, UploadFile, status
from pypdf import PdfReader

from .config import Settings

ALLOWED_EXTENSIONS = {".txt", ".docx", ".pdf"}


def _safe_original_name(name: str | None) -> str:
    cleaned = Path(name or "document").name
    return re.sub(r"[^\w.() -]", "_", cleaned, flags=re.UNICODE)[:255]


def _verify_signature(extension: str, data: bytes) -> None:
    if extension == ".pdf" and not data.startswith(b"%PDF"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Файл не является корректным PDF")
    if extension == ".docx" and not data.startswith(b"PK"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Файл не является корректным DOCX")


def extract_text(extension: str, data: bytes, *, public_demo: bool = False) -> str:
    try:
        if extension == ".txt":
            for encoding in ("utf-8-sig", "utf-8", "cp1251"):
                try:
                    return data.decode(encoding).strip()
                except UnicodeDecodeError:
                    continue
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не удалось определить кодировку TXT")
        if extension == ".docx":
            if public_demo:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    entries = archive.infolist()
                    if (len(entries) > 128 or sum(entry.file_size for entry in entries) > 8_000_000
                            or len({entry.filename for entry in entries}) != len(entries)
                            or any(entry.file_size > 3_000_000 or entry.flag_bits & 1 for entry in entries)):
                        raise HTTPException(413, "DOCX превышает безопасный предел демонстрации")
            document = Document(io.BytesIO(data))
            return "\n".join(p.text for p in document.paragraphs if p.text.strip()).strip()
        if extension == ".pdf":
            reader = PdfReader(io.BytesIO(data), strict=public_demo)
            if public_demo and (reader.is_encrypted or len(reader.pages) > 25):
                raise HTTPException(413, "Для демонстрации нужен PDF до 25 страниц без пароля")
            return "\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
    except HTTPException:
        raise
    except Exception as exc:
        label = extension.lstrip(".").upper()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Не удалось прочитать {label}: файл повреждён") from exc
    raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Неподдерживаемый формат файла")


def extract_demo_document(extension: str, data: bytes) -> str:
    # Use a separate process for compressed/untrusted document formats. It gets no
    # credentials and times out before using the cloud function's whole wall time.
    environment = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR") if name in os.environ}
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "app.document_sandbox", extension],
            cwd=Path(__file__).resolve().parents[1], input=data, capture_output=True, check=True,
            timeout=15, env=environment,
        )
        result = json.loads(completed.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise HTTPException(422, "Документ не удалось безопасно обработать. Используйте короткий PDF, DOCX или TXT") from None
    if result["status"] != 200:
        raise HTTPException(result["status"], result["detail"])
    return result["text"]


async def save_and_extract(upload: UploadFile, settings: Settings) -> tuple[str, str, str]:
    original_name = _safe_original_name(upload.filename)
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "Поддерживаются только файлы TXT, DOCX и PDF",
        )
    data = await upload.read(settings.max_document_bytes + 1)
    if len(data) > settings.max_document_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Файл превышает лимит {settings.max_document_bytes / 1_000_000:g} МБ")
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Файл пуст")
    _verify_signature(extension, data)
    text = (extract_demo_document(extension, data) if settings.public_demo and extension != ".txt"
            else extract_text(extension, data))
    if extension == ".pdf" and not text:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "В этом PDF не удалось найти текст. Вставьте текст вручную или загрузите другой файл",
        )
    if len(text) < 20:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "В документе слишком мало текста для анализа")
    if len(text) > settings.max_text_chars:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Извлечённый текст превышает допустимый лимит")
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{extension}"
    (settings.storage_dir / stored_name).write_bytes(data)
    return original_name, stored_name, text


def content_type_for(filename: str) -> str:
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"
