import asyncio
import hashlib
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import certifi
import psycopg
from fastapi.testclient import TestClient
from vercel.queue import get_subscriptions

import worker
from index import app
from media import VENDOR, MediaError, extract_audio, mock_summarize, mock_transcribe
from settings import connect as connect_preview_database


class PreviewTest(unittest.TestCase):
    def test_preview_only_and_subscription_metadata(self):
        with patch.dict(os.environ, {"VERCEL_ENV": "production", "HW7_PREVIEW_ENABLED": "1"}):
            self.assertEqual(TestClient(app).get("/api/preview/python").status_code, 404)
        with patch.dict(os.environ, {"VERCEL_ENV": "preview", "HW7_PREVIEW_ENABLED": "1"}):
            client = TestClient(app)
            self.assertEqual(client.get("/api/preview/python").json()["mode"], "MOCK")
            self.assertEqual(client.post("/api/preview/jobs", json={"media_type": "video/mp4", "size": 100000001}).status_code, 422)
        self.assertTrue(get_subscriptions())
        with self.assertRaisesRegex(RuntimeError, "controlled_retry"):
            asyncio.run(worker.process({"scenario": "retry"}, 1))

    def test_state_error_logs_only_safe_diagnostics(self):
        client = TestClient(app)
        missing_job = "/api/preview/jobs/00000000-0000-4000-8000-000000000000"
        secret_marker = "sensitive_marker_in_exception"
        db = MagicMock()
        db.execute.side_effect = psycopg.errors.InsufficientPrivilege(secret_marker)

        with patch.dict(os.environ, {"VERCEL_ENV": "preview", "HW7_PREVIEW_ENABLED": "1",
                                     "HW7_PREVIEW_DATABASE_URL": ""}):
            with self.assertLogs("hw7.preview", level="WARNING") as diagnostic:
                missing = client.get(missing_job)
                with patch("index.connect", side_effect=psycopg.OperationalError(
                    f"SSL error: certificate verify failed {secret_marker}",
                )):
                    tls_error = client.get(missing_job)
                with patch("index.connect") as connect:
                    connect.return_value.__enter__.return_value = db
                    permission = client.post("/api/preview/jobs", json={"media_type": "video/mp4", "size": 10})

        for response, entry, fields in zip((missing, tls_error, permission), diagnostic.output, (
            "stage=configuration category=dsn_missing sqlstate=-",
            "stage=connect category=tls_certificate sqlstate=-",
            "stage=insert category=permission sqlstate=42501",
        ), strict=True):
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "preview_state_unavailable"})
            self.assertRegex(response.headers["x-hw7-request-id"], r"^[0-9a-f]{32}$")
            self.assertIn(f"{fields} request_id={response.headers['x-hw7-request-id']}", entry)
            self.assertNotIn(secret_marker, entry)
            self.assertNotIn("Traceback", entry)

    def test_neon_connection_verifies_tls_with_packaged_root_certificates(self):
        dsn = "postgresql://synthetic.neon.tech/hw7_preview?sslmode=require"
        with patch.dict(os.environ, {"HW7_PREVIEW_DATABASE_URL": dsn}):
            with patch("settings.psycopg.connect") as connect:
                connect_preview_database()
        self.assertEqual(connect.call_args.kwargs["sslmode"], "verify-full")
        self.assertEqual(connect.call_args.kwargs["sslrootcert"], certifi.where())
        self.assertTrue(Path(certifi.where()).is_file())

    def test_completed_delivery_skips_processing_and_cleanup(self):
        job_id = uuid4()
        message = SimpleNamespace(message_id="synthetic-delivery", metadata=SimpleNamespace(delivery_count=2))
        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [
            {"locked": True}, {"id": job_id, "state": "succeeded", "cleaned_at": "already-cleaned"},
        ]
        with patch.object(worker, "connect") as connect, patch.object(worker, "process", new_callable=AsyncMock) as process:
            connect.return_value.__enter__.return_value = db
            with patch.object(worker, "clean_object", new_callable=AsyncMock) as cleanup:
                asyncio.run(worker.run_delivery(message, job_id))
                cleanup.assert_not_awaited()
            process.assert_not_awaited()
        self.assertIn("INSERT INTO hw7_preview_deliveries", db.execute.call_args[0][0])

    def test_synthetic_media(self):
        ffmpeg = VENDOR / "ffmpeg" if (VENDOR / "ffmpeg").exists() else Path(shutil.which("ffmpeg") or "ffmpeg")
        ffprobe = VENDOR / "ffprobe" if (VENDOR / "ffprobe").exists() else Path(shutil.which("ffprobe") or "ffprobe")
        with TemporaryDirectory(prefix="hw7-media-fixtures-") as tmp:
            directory = Path(tmp)
            for filename, source, codec in (
                ("large.mp4", "testsrc2=s=1280x720:r=30:d=8", ["-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac"]),
                ("tone.webm", "testsrc2=s=192x108:r=20:d=2", ["-c:v", "libvpx", "-deadline", "realtime", "-c:a", "libopus"]),
                ("silent.mp4", "testsrc2=s=192x108:r=20:d=2", ["-c:v", "mpeg4", "-an"]),
            ):
                target = directory / filename
                command = [str(ffmpeg), "-nostdin", "-v", "error", "-f", "lavfi", "-i", source]
                if filename != "silent.mp4":
                    command.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-shortest"])
                command.extend([*codec, str(target)])
                subprocess.run(command, check=True, timeout=50)
                if filename == "silent.mp4":
                    with self.assertRaisesRegex(MediaError, "no_audio"):
                        extract_audio(target, target.with_suffix(".wav"), "video/mp4", ffmpeg, ffprobe)
                    continue
                audio = target.with_suffix(".wav")
                result = extract_audio(target, audio, f"video/{target.suffix[1:]}", ffmpeg, ffprobe)
                self.assertEqual(mock_summarize(mock_transcribe(audio))["mode"], "MOCK")
                with target.open("rb") as stream:
                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                print(filename, target.stat().st_size, checksum, result, flush=True)
            self.assertGreater((directory / "large.mp4").stat().st_size, 4_500_000)
            invalid = directory / "invalid.mp4"
            invalid.write_text("Synthetic input with no video container", encoding="utf-8")
            with self.assertRaisesRegex(MediaError, "unsupported_media"):
                extract_audio(invalid, directory / "invalid.wav", "video/mp4", ffmpeg, ffprobe)
        self.assertFalse(directory.exists())


if __name__ == "__main__":
    unittest.main()
