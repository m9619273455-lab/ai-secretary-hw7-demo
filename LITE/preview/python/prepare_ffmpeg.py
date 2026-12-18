import hashlib
import platform
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.request import urlopen

TAG = "autobuild-2026-12-13-12-49"
ASSET = "ffmpeg-n8.1.4-18-g22b33bc196-linux64-lgpl-8.1.tar.xz"
URL = f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/{TAG}/{ASSET}"
ARCHIVE_SHA256 = "9ace05149d54470ffd49eb9db1ce2ecfc9bdb3431f921c6a617335e9532edf6b"
ARCHIVE_BYTES = 56_527_484
EXECUTABLES = {"ffmpeg", "ffprobe"}


def install(output: Path, archive: Path):
    digest = hashlib.sha256()
    with archive.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    if archive.stat().st_size != ARCHIVE_BYTES or digest.hexdigest() != ARCHIVE_SHA256:
        raise RuntimeError("FFmpeg archive integrity check failed")
    output.mkdir(parents=True, exist_ok=True)
    installed = set()
    with tarfile.open(archive, "r|xz") as package:
        for member in package:
            path = PurePosixPath(member.name)
            name = path.name
            binary = path.parent.name == "bin" and name in EXECUTABLES
            notice = name.upper().startswith(("LICENSE", "COPYING"))
            if not member.isfile() or not (binary or notice):
                continue
            target = output / (name if binary else "license-" + name)
            with package.extractfile(member) as source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            if binary:
                with target.open("rb") as source:
                    header = source.read(20)
                if header[:5] != b"\x7fELF\x02" or header[18:20] != b"\x3e\x00":
                    raise RuntimeError("Expected a Linux x86-64 ELF binary")
                target.chmod(0o755)
                installed.add(name)
                print(f"{name}: {target.stat().st_size} bytes")
    if installed != EXECUTABLES:
        raise RuntimeError("The pinned archive did not contain both programs")


def prepare():
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise RuntimeError("FFmpeg bundle is for Linux x86-64")
    with TemporaryDirectory(prefix="hw7-ffmpeg-build-") as directory:
        archive = Path(directory) / ASSET
        with urlopen(URL, timeout=60) as response, archive.open("xb") as target:
            remaining = ARCHIVE_BYTES
            while chunk := response.read(min(remaining + 1, 1024 * 1024)):
                if len(chunk) > remaining:
                    raise RuntimeError("Unexpected FFmpeg archive size")
                target.write(chunk)
                remaining -= len(chunk)
        install(Path(__file__).resolve().parent / "vendor", archive)


if __name__ == "__main__":
    prepare()
