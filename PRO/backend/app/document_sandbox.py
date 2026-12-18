"""Bounded public-demo extraction child process."""

import json
import sys

from fastapi import HTTPException

from .files import extract_text


def main():
    if sys.platform == "linux":
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (384 * 1024 ** 2, 384 * 1024 ** 2))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 12))
    try:
        text = extract_text(sys.argv[1], sys.stdin.buffer.read(2_000_001), public_demo=True)
        if len(text) > 9000:
            raise HTTPException(413, "Извлечённый текст превышает лимит демонстрации")
        result = {"status": 200, "text": text}
    except HTTPException as error:
        result = {"status": error.status_code, "detail": error.detail}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
