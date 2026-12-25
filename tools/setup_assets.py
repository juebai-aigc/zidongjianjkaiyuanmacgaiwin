"""安装时准备运行资源：FFmpeg、贴纸库、人脸与语音模型。

花字库、字体和内置素材随仓库一起发布；大体积的贴纸库和模型优先从离线包读取，缺失时从 GitHub Releases 下载。
所有资源都解压到程序实际读取的路径，重复运行会跳过已完成的下载。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
RELEASE_BASE = 'https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/download/assets-v1'
MARKER = ".editroom-assets-source"
SHA256 = {'bangfu-stickers.zip': '0384f5da0051060527ab4f49000372ca6c23200759b2d60af98873bf5b80db7a', 'bangfu-models.zip': 'ec089514dd3eb58218582bb774c81af26ecbc60b163a8394e6e3d7215de9c25b'}
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
USER_AGENT = "Editroom-Windows-Setup/1.0"


def download(url: str, target: Path, expected_sha256: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".download")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            total = int(response.headers.get("Content-Length", "0") or 0)
            received = 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                output.write(block)
                digest.update(block)
                received += len(block)
                if total:
                    print(f"  {received * 100 // total}%", end="\r", flush=True)
        if total and received != total:
            raise RuntimeError(f"下载不完整：{url}（{received}/{total} 字节）")
        if expected_sha256 and digest.hexdigest().lower() != expected_sha256.lower():
            raise RuntimeError(f"文件校验失败：{url}")
        temporary.replace(target)
        if total:
            print()
    finally:
        if temporary.exists():
            temporary.unlink()


def _fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace").strip()


def _relative(entry_name: str, prefix: str) -> PurePosixPath | None:
    name = entry_name.replace("\\", "/")
    if not name.startswith(prefix) or name.endswith("/"):
        return None
    relative = PurePosixPath(name[len(prefix) :])
    if relative.is_absolute() or not relative.parts:
        raise RuntimeError(f"资源包包含不安全路径：{entry_name}")
    for part in relative.parts:
        if part in {".", ".."} or ":" in part or "\x00" in part:
            raise RuntimeError(f"资源包包含不安全路径：{entry_name}")
    return relative


def extract_packages(url: str, jobs: list[tuple[Path, str, tuple[str, ...]]]) -> None:
    """一次下载，按各自前缀解压到多个目标目录；jobs 为 (目标目录, 包内前缀, 必需文件)。"""
    pending = []
    for target, prefix, required in jobs:
        marker = target / MARKER
        stamp = f"{url}\n{prefix}"
        done = (
            marker.is_file()
            and marker.read_text(encoding="utf-8").strip() == stamp
            and all((target / item).is_file() for item in required)
        )
        if not done:
            pending.append((target, prefix, required, marker, stamp))
    if not pending:
        return
    with tempfile.TemporaryDirectory(prefix="editroom-assets-") as temporary:
        name = url.rsplit('/', 1)[-1]
        expected = SHA256[name]
        archive = ROOT / 'offline_assets' / name
        if archive.is_file():
            print(f'校验离线资源：{name}')
            digest = hashlib.sha256()
            with archive.open('rb') as stream:
                for block in iter(lambda: stream.read(4194304), b''):
                    digest.update(block)
            if digest.hexdigest() != expected:
                raise RuntimeError(f'离线包校验失败，请替换或移走后重试：{archive}')
        else:
            archive = Path(temporary) / name
            print(f'从 GitHub Releases 下载：{name}')
            download(url, archive, expected_sha256=expected)
        with zipfile.ZipFile(archive) as bundle:
            entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
            for target, prefix, required, marker, stamp in pending:
                target.mkdir(parents=True, exist_ok=True)
                count = 0
                for entry in entries:
                    relative = _relative(entry.filename, prefix)
                    if relative is None:
                        continue
                    output = target.joinpath(*relative.parts)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(entry) as source, output.open("wb") as destination:
                        shutil.copyfileobj(source, destination)
                    count += 1
                if count == 0:
                    raise RuntimeError(f"资源包内未找到 {prefix} 路径")
                missing = [item for item in required if not (target / item).is_file()]
                if missing:
                    raise RuntimeError(f"资源包缺少必要文件：{'、'.join(missing)}")
                marker.write_text(stamp, encoding="utf-8")
                print(f"  已解压 {count} 个文件到 {target.relative_to(ROOT)}")


def _runs(path: Path) -> bool:
    try:
        result = subprocess.run(
            [str(path), "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def setup_ffmpeg() -> None:
    binaries = [ROOT / "bin" / "ffmpeg.exe", ROOT / "bin" / "ffprobe.exe"]
    if all(path.is_file() and _runs(path) for path in binaries):
        return
    url = os.environ.get("EDITROOM_FFMPEG_URL", FFMPEG_URL).strip()
    if not url.startswith("https://"):
        raise RuntimeError("FFmpeg 下载地址必须使用 HTTPS。")
    checksum = os.environ.get("EDITROOM_FFMPEG_SHA256", "").strip()
    if not checksum:
        try:
            checksum = _fetch_text(url + ".sha256").split()[0]
        except Exception as error:  # noqa: BLE001 - 拿不到校验值就不下载可执行文件
            raise RuntimeError(f"无法获取 FFmpeg 校验值：{error}") from error
    if len(checksum) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in checksum):
        raise RuntimeError("FFmpeg 校验值格式不正确。")
    with tempfile.TemporaryDirectory(prefix="editroom-ffmpeg-") as temporary:
        archive = Path(temporary) / "ffmpeg.zip"
        print("下载 FFmpeg")
        download(url, archive, expected_sha256=checksum)
        with zipfile.ZipFile(archive) as bundle:
            found: dict[str, str] = {}
            for name in bundle.namelist():
                if name.endswith("/"):
                    continue
                base = PurePosixPath(name.replace("\\", "/")).name.lower()
                if base in {"ffmpeg.exe", "ffprobe.exe"}:
                    found[base] = name
            if len(found) != 2:
                raise RuntimeError("FFmpeg ZIP 中必须同时包含 ffmpeg.exe 和 ffprobe.exe。")
            (ROOT / "bin").mkdir(exist_ok=True)
            for base, member in found.items():
                with bundle.open(member) as source, (ROOT / "bin" / base).open("wb") as destination:
                    shutil.copyfileobj(source, destination)
    if not all(_runs(path) for path in binaries):
        raise RuntimeError("FFmpeg 无法运行，请检查下载文件是否完整。")


def _check_sticker_catalog(target: Path) -> None:
    try:
        data = json.loads((target / "metadata" / "catalog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError(f"贴纸库索引无法读取：{error}") from error
    assets = data.get("assets") or []
    if not assets:
        raise RuntimeError("贴纸库索引为空。")
    missing = [item for item in assets if not (target / str(item.get("relative_path") or "")).is_file()]
    if missing:
        raise RuntimeError(f"贴纸库缺少 {len(missing)} 个素材文件，请检查下载是否完整。")


def main() -> int:
    try:
        library = ROOT / "assets" / "library"
        required_files = (
            ROOT / "assets" / "stickers" / "index.json",
            ROOT / "assets" / "flower" / "templates.json",
            library / "flowers" / "index.json",
            library / "fonts" / "index.json",
            library / "music" / "index.json",
        )
        for path in required_files:
            if not path.is_file():
                raise RuntimeError(f"发布副本缺少资源：{path.relative_to(ROOT)}")
        setup_ffmpeg()
        stickers = library / "stickers"
        extract_packages(f"{RELEASE_BASE}/bangfu-stickers.zip", [(stickers, "stickers/", ("metadata/catalog.json",))])
        _check_sticker_catalog(stickers)
        models = ROOT / "assets" / "models"
        extract_packages(
            f"{RELEASE_BASE}/bangfu-models.zip",
            [
                (models, "models/face/", ("face_detection_yunet_2023mar.onnx",)),
                (
                    models / "faster-whisper-small",
                    "models/faster-whisper-small/",
                    ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"),
                ),
            ],
        )
    except Exception as error:  # noqa: BLE001 - 安装脚本统一给出失败原因
        print(f"资源配置失败：{error}", file=sys.stderr)
        return 1
    print("运行资源已准备完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
