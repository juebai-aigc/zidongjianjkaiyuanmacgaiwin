from __future__ import annotations

import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COS = "https://bangfu-assets-1313240594.cos.ap-guangzhou.myqcloud.com"


def download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".download")
    request = urllib.request.Request(url, headers={"User-Agent": "Editroom-Windows-Setup/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
        total = int(response.headers.get("Content-Length", "0"))
        received = 0
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            output.write(block)
            received += len(block)
            if total:
                print(f"  {received * 100 // total}%", end="\r", flush=True)
    temporary.replace(target)


def extract(url: str, target: Path, prefix: str) -> None:
    marker = target / ".editroom-cos-source"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == url:
        return
    with tempfile.TemporaryDirectory(prefix="editroom-assets-") as temporary:
        archive = Path(temporary) / "assets.zip"
        print(f"下载 {url.rsplit('/', 1)[-1]}")
        download(url, archive)
        staging = Path(temporary) / "unpacked"
        staging.mkdir()
        with zipfile.ZipFile(archive) as bundle:
            entries = [entry for entry in bundle.infolist() if entry.filename.startswith(prefix) and not entry.is_dir()]
            if not entries:
                raise RuntimeError(f"资源包内未找到 {prefix} 路径")
            base = prefix.rstrip("/") + "/"
            for entry in entries:
                relative = Path(entry.filename[len(base):])
                if relative.is_absolute() or ".." in relative.parts:
                    raise RuntimeError(f"资源包包含不安全路径：{entry.filename}")
                output = staging / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as source, output.open("wb") as destination:
                    shutil.copyfileobj(source, destination)
        target.mkdir(parents=True, exist_ok=True)
        for source in staging.rglob("*"):
            if source.is_file():
                destination = target / source.relative_to(staging)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        marker.write_text(url, encoding="utf-8")
        print()


def setup_ffmpeg() -> None:
    binaries = [ROOT / "bin" / "ffmpeg.exe", ROOT / "bin" / "ffprobe.exe"]
    if all(path.is_file() for path in binaries):
        return
    url = os.environ.get("EDITROOM_FFMPEG_URL", "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip").strip()
    if not url.startswith("https://"):
        raise RuntimeError("FFmpeg 下载地址必须使用 HTTPS。")
    with tempfile.TemporaryDirectory(prefix="editroom-ffmpeg-") as temporary:
        archive = Path(temporary) / "ffmpeg.zip"
        print("下载 FFmpeg")
        download(url, archive)
        with zipfile.ZipFile(archive) as bundle:
            found: dict[str, str] = {}
            for name in bundle.namelist():
                base = Path(name).name.lower()
                if base in {"ffmpeg.exe", "ffprobe.exe"}:
                    found[base] = name
            if len(found) != 2:
                raise RuntimeError("FFmpeg ZIP 中必须同时包含 ffmpeg.exe 和 ffprobe.exe。")
            (ROOT / "bin").mkdir(exist_ok=True)
            for base, member in found.items():
                bundle.extract(member, Path(temporary) / "unpacked")
                shutil.copy2(Path(temporary) / "unpacked" / member, ROOT / "bin" / base)


def main() -> int:
    try:
        library = ROOT / "assets" / "library"
        for index in (library / "flowers" / "index.json", library / "fonts" / "index.json"):
            if not index.is_file():
                raise RuntimeError(f"发布副本缺少资源索引：{index.relative_to(ROOT)}")
        setup_ffmpeg()
        extract(f"{COS}/bangfu-stickers.zip", library / "stickers", "stickers/")
        extract(f"{COS}/bangfu-models.zip", ROOT / "assets" / "models", "models/face/")
    except Exception as error:
        print(f"资源配置失败：{error}", file=sys.stderr)
        return 1
    print("运行资源已准备完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
