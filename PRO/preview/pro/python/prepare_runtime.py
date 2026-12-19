import hashlib
import io
import zipfile
from pathlib import Path
from urllib.request import urlopen

from packed_media import verify_pinned_archive
from prepare_ffmpeg import ASSET, prepare
from preview_profile import DEMO


FONT_URL = "https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.zip"
FONT_SHA256 = "7576310b219e04159d35ff61dd4a4ec4cdba4f35c00e002a136f00e96a908b0a"
FONT_SIZE = 5_522_795


def install_fonts(target: Path, data: bytes) -> None:
    if len(data) != FONT_SIZE or hashlib.sha256(data).hexdigest() != FONT_SHA256:
        raise RuntimeError("DejaVu archive integrity check failed")
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        for name in ("ttf/DejaVuSans.ttf", "ttf/DejaVuSans-Bold.ttf", "LICENSE"):
            (target / Path(name).name).write_bytes(package.read(f"dejavu-fonts-ttf-2.37/{name}"))


def prepare_demo(vendor: Path) -> None:
    inputs = vendor.parent / "build-inputs"
    archive = inputs / "ffmpeg.tar.xz"
    verify_pinned_archive(archive)
    font_archive = inputs / "dejavu-fonts-ttf-2.37.zip"
    with font_archive.open("rb") as source:
        install_fonts(vendor / "fonts", source.read(FONT_SIZE + 1))
    installed = archive.replace(vendor / ASSET)
    font_archive.unlink()
    inputs.rmdir()
    print(f"Verified local FFmpeg archive ({installed.stat().st_size} bytes) and DejaVu 2.37")


def prepare_preview(vendor: Path) -> None:
    prepare()
    with urlopen(FONT_URL, timeout=45) as response:
        install_fonts(vendor / "fonts", response.read(FONT_SIZE + 1))


if __name__ == "__main__":
    vendor = Path(__file__).resolve().parent / "vendor"
    (prepare_demo if DEMO else prepare_preview)(vendor)
