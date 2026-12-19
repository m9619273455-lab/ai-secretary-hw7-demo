"""Use the same pinned FFmpeg release with a smaller public demo package."""

from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import gettempdir, mkstemp

from prepare_ffmpeg import ARCHIVE_BYTES, ARCHIVE_SHA256, ASSET, EXECUTABLES, install


def verify_pinned_archive(archive: Path) -> None:
    with archive.open("rb") as source:
        if os.fstat(source.fileno()).st_size != ARCHIVE_BYTES:
            raise RuntimeError("Unexpected FFmpeg archive size")
        if hashlib.file_digest(source, "sha256").hexdigest() != ARCHIVE_SHA256:
            raise RuntimeError("FFmpeg archive integrity check failed")


def verify_release(directory: Path) -> None:
    license_file = directory / "license-LICENSE.txt"
    if not license_file.is_file() or license_file.stat().st_size == 0:
        raise RuntimeError("Pinned release is missing its license")
    build = "n8.1.4-18-g22b33bc196-20261213"
    for name in sorted(EXECUTABLES):
        output = subprocess.run([str(directory / name), "-version"], check=True,
                                capture_output=True, text=True, timeout=3).stdout
        if not output.startswith(f"{name} version {build} "):
            raise RuntimeError(f"Unexpected {name} release version")
        print(f"{name} version {build}")


def check_private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("FFmpeg cache must be a private directory")


def cache_directory() -> Path:
    target = Path(gettempdir()) / f"hw7-media-{ARCHIVE_SHA256}"
    target.mkdir(mode=0o700, exist_ok=True)
    check_private_directory(target)
    return target


def tool_launchers(vendor: Path) -> Path:
    """Prepare cheap executable entry points, without unpacking on API startup."""
    if not os.path.isabs(sys.executable) or any(character.isspace() for character in sys.executable):
        raise RuntimeError("Expected an absolute Python executable without whitespace")
    module_root = str(Path(__file__).resolve().parent)
    vendor_root = str(vendor.resolve())
    identity = "\0".join((sys.executable, module_root, vendor_root)).encode("utf-8")
    launchers = cache_directory() / ("launchers-" + hashlib.sha256(identity).hexdigest())
    launchers.mkdir(mode=0o700, exist_ok=True)
    check_private_directory(launchers)
    for name in EXECUTABLES:
        script = (
            f"#!{sys.executable}\n"
            "import sys\n"
            f"sys.path.insert(0, {module_root!r})\n"
            "from packed_media import launch\n"
            f"launch({name!r}, {vendor_root!r})\n"
        )
        descriptor, filename = mkstemp(prefix=".launcher-", dir=launchers)
        temporary = Path(filename)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                file.write(script)
            temporary.chmod(0o700)
            temporary.replace(launchers / name)
        finally:
            temporary.unlink(missing_ok=True)
    return launchers


def launch(name: str, vendor: str) -> None:
    if name not in EXECUTABLES:
        raise RuntimeError("Unsupported FFmpeg tool")
    # The inherited installer reports file sizes. Keep ffprobe's stdout machine-readable.
    with redirect_stdout(sys.stderr):
        binary = str(materialize_pinned_tools(Path(vendor)) / name)
    os.execv(binary, [binary, *sys.argv[1:]])


def materialize_pinned_tools(vendor: Path) -> Path:
    """Publish both tools together and reuse the cache across local invocations."""
    import fcntl

    target = cache_directory()
    ready, staging = target / "ready", target / "staging"
    descriptor = os.open(target / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "rb") as lock:
        lock_info = os.fstat(lock.fileno())
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.getuid() or lock_info.st_mode & 0o077:
            raise RuntimeError("FFmpeg cache lock must be a private regular file")
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not ready.exists() and not ready.is_symlink():
            if staging.exists() or staging.is_symlink():
                # Remove interrupted work under the same lock before reserving
                # space for the next extraction.
                check_private_directory(staging)
                shutil.rmtree(staging)
            staging.mkdir(mode=0o700)
            install(staging, vendor / ASSET)
            verify_release(staging)
            staging.rename(ready)
        check_private_directory(ready)
        for name in EXECUTABLES:
            file = (ready / name).lstat()
            if not stat.S_ISREG(file.st_mode) or file.st_uid != os.getuid() or not file.st_mode & stat.S_IXUSR:
                raise RuntimeError("FFmpeg cache executable is invalid")
    return ready
