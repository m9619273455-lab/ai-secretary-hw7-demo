"""Use the same pinned FFmpeg release with a smaller public demo package."""

from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import os
import shutil
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, gettempdir, mkstemp
from urllib.request import urlopen

from prepare_ffmpeg import ARCHIVE_BYTES, ARCHIVE_SHA256, ASSET, EXECUTABLES, URL, install


def fetch_pinned_archive(vendor: Path) -> None:
    """Keep only the verified compressed release in the deployment bundle."""
    vendor.mkdir(parents=True, exist_ok=True)
    target = vendor / ASSET
    with NamedTemporaryFile(prefix=".media-", dir=vendor, delete=False) as output:
        temporary = Path(output.name)
    try:
        digest = hashlib.sha256()
        size = 0
        with urlopen(URL, timeout=60) as response, temporary.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > ARCHIVE_BYTES:
                    raise RuntimeError("Unexpected FFmpeg archive size")
                digest.update(chunk)
                output.write(chunk)
        if size != ARCHIVE_BYTES or digest.hexdigest() != ARCHIVE_SHA256:
            raise RuntimeError("FFmpeg archive integrity check failed")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Pinned FFmpeg archive: {size} bytes")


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
            staging.rename(ready)
        check_private_directory(ready)
        for name in EXECUTABLES:
            file = (ready / name).lstat()
            if not stat.S_ISREG(file.st_mode) or file.st_uid != os.getuid() or not file.st_mode & stat.S_IXUSR:
                raise RuntimeError("FFmpeg cache executable is invalid")
    return ready
