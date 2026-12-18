from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic
from urllib.parse import urljoin, urlsplit

from fastapi import HTTPException
from httpx2 import Client, RequestError, Response, TimeoutException

from .video import validate_video_input


PUBLIC_API = "https://cloud-api.yandex.net/v1/disk/public/resources"
SHARE_HOSTS = {"disk.yandex.ru", "disk.yandex.com", "disk.yandex.net", "disk.360.yandex.ru", "yadi.sk"}
DOWNLOAD_HOSTS = {"downloader.disk.yandex.ru", "downloader.disk.yandex.net", "downloader.dst.yandex.ru"}
DOWNLOAD_REDIRECT_HOSTS = DOWNLOAD_HOSTS | {"mds.storage.yandex.net"}
REDIRECTS = {301, 302, 303, 307, 308}
UNAVAILABLE = "Файл на Яндекс Диске недоступен. Проверьте ссылку и разрешение на скачивание"
BAD_RESPONSE = "Яндекс Диск вернул неожиданный ответ. Попробуйте позже"
TIMEOUT = "Истекло время скачивания с Яндекс Диска. Попробуйте ещё раз"


def _trusted_url(value: str, allowed_hosts: set[str]) -> bool:
    if not value or len(value) > 8192 or re.search(r"[\x00-\x20\x7f\\]", value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and parsed.netloc.lower() in allowed_hosts and bool(parsed.path)
    except ValueError:
        return False


def public_key(value: str) -> str:
    link = value.strip()
    if _trusted_url(link, SHARE_HOSTS):
        parsed = urlsplit(link)
        if re.fullmatch(r"/(?:d|i)/[A-Za-z0-9_-]{1,256}/?", parsed.path):
            return f"https://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"
    raise HTTPException(422, "Вставьте публичную HTTPS-ссылку Яндекс Диска на один видеофайл")


def _check_response(response: Response) -> None:
    if response.status_code in {400, 401, 403, 404, 410, 451}:
        raise HTTPException(422, UNAVAILABLE)
    if response.status_code == 429:
        raise HTTPException(503, "Лимит запросов Яндекс Диска исчерпан. Попробуйте позже")
    if response.status_code != 200:
        raise HTTPException(502, BAD_RESPONSE)
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(502, BAD_RESPONSE)


def _read_json(client: Client, url: str, params: dict[str, str], deadline: float) -> dict:
    with client.stream("GET", url, params=params) as response:
        _check_response(response)
        body = bytearray()
        for chunk in response.iter_bytes():
            if monotonic() > deadline:
                raise HTTPException(504, TIMEOUT)
            if len(body) + len(chunk) > 65536:
                raise HTTPException(502, BAD_RESPONSE)
            body.extend(chunk)
    try:
        result = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(502, BAD_RESPONSE) from None
    if not isinstance(result, dict):
        raise HTTPException(502, BAD_RESPONSE)
    return result


def _download_chunks(response: Response, size: int, max_bytes: int, deadline: float) -> Iterator[bytes]:
    received = 0
    for chunk in response.iter_raw():
        if monotonic() > deadline:
            raise HTTPException(504, TIMEOUT)
        received += len(chunk)
        if received > max_bytes:
            raise HTTPException(413, f"Видео превышает лимит {max_bytes / 1_000_000:g} МБ")
        if received > size:
            raise HTTPException(422, "Размер скачанного видео не совпал с размером на Яндекс Диске")
        yield chunk
    if received != size:
        raise HTTPException(422, "Яндекс Диск передал видео не полностью. Попробуйте скачать снова")


@contextmanager
def download_public_video(link: str, max_bytes: int) -> Iterator[tuple[str, int, Iterator[bytes]]]:
    params = {"public_key": public_key(link)}
    deadline = monotonic() + 90
    try:
        with Client(timeout=12, follow_redirects=False, trust_env=False, headers={"Accept-Encoding": "identity"}) as client:
            metadata = _read_json(client, PUBLIC_API, {**params, "fields": "type,name,size"}, deadline)
            if metadata.get("type") != "file":
                raise HTTPException(422, "Ссылка должна вести на отдельный видеофайл, а не на папку")
            filename, size = metadata.get("name"), metadata.get("size")
            if not isinstance(filename, str) or not filename or type(size) is not int or size < 0:
                raise HTTPException(502, BAD_RESPONSE)
            validate_video_input(filename, size, max_bytes)
            grant = _read_json(client, f"{PUBLIC_API}/download", params, deadline)
            href = grant.get("href")
            if not isinstance(href, str) or grant.get("method") != "GET" or grant.get("templated") is not False:
                raise HTTPException(502, BAD_RESPONSE)

            if not _trusted_url(href, DOWNLOAD_HOSTS):
                raise HTTPException(502, "Яндекс Диск вернул неподдерживаемый адрес скачивания")
            for _ in range(4):
                if monotonic() > deadline:
                    raise HTTPException(504, TIMEOUT)
                with client.stream("GET", href) as response:
                    if response.status_code in REDIRECTS and response.headers.get("location"):
                        try:
                            href = urljoin(href, response.headers["location"])
                        except ValueError:
                            raise HTTPException(502, BAD_RESPONSE) from None
                        if not _trusted_url(href, DOWNLOAD_REDIRECT_HOSTS):
                            raise HTTPException(502, "Яндекс Диск вернул неподдерживаемый адрес скачивания")
                        continue
                    _check_response(response)
                    if response.headers.get("content-type", "").partition(";")[0].lower() in {"text/html", "application/json"}:
                        raise HTTPException(422, UNAVAILABLE)
                    content_length = response.headers.get("content-length")
                    if content_length is not None:
                        if not content_length.isascii() or not content_length.isdecimal() or len(content_length) > 20:
                            raise HTTPException(502, BAD_RESPONSE)
                        validate_video_input(filename, int(content_length), max_bytes)
                    yield filename, size, _download_chunks(response, size, max_bytes, deadline)
                    return
            raise HTTPException(502, "Слишком много перенаправлений при скачивании с Яндекс Диска")
    except TimeoutException:
        raise HTTPException(504, TIMEOUT) from None
    except RequestError:
        raise HTTPException(502, "Не удалось скачать видео с Яндекс Диска. Проверьте связь и попробуйте ещё раз") from None
