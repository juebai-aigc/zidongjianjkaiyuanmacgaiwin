"""在线更新检查（移植 Editroom/App/Updates.swift 的检查与版本比对）。

macOS 版用 Sparkle 风格的 feed；Windows 版读同一份 JSON：
    {"version": "0.2.0", "url": "https://…/Editroom-0.2.0.exe", "notes": "…"}
不给地址就不联网，菜单里只提示“未配置更新源”。
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

DEFAULT_FEED = ""


@dataclass
class Update:
    version: str
    url: str = ""
    notes: str = ""


def version_tuple(text: str) -> tuple[int, ...]:
    """`1.2.3` → (1, 2, 3)；非数字段按 0，方便和 feed 里的版本比大小。"""
    parts = [int(piece) for piece in re.findall(r"\d+", text or "")][:4]
    return tuple(parts + [0] * (4 - len(parts)))


def is_newer(candidate: str, current: str = __version__) -> bool:
    return version_tuple(candidate) > version_tuple(current)


def parse_feed(data: str) -> Update | None:
    """读 feed 文本；缺 version 就当没有更新。"""
    try:
        payload = json.loads(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    version = str(payload.get("version") or "").strip()
    if not version:
        return None
    return Update(
        version=version,
        url=str(payload.get("url") or "").strip(),
        notes=str(payload.get("notes") or "").strip(),
    )


def _read(address: str, timeout: float) -> str | None:
    """读更新源：可以是 http(s) 地址，也可以是本机/局域网上的 JSON 文件路径。"""
    local = address[7:] if address.lower().startswith("file://") else address
    if not address.lower().startswith(("http://", "https://")):
        try:
            return Path(local).read_text(encoding="utf-8")[:200_000]
        except (OSError, UnicodeDecodeError):
            return None
    try:
        with urllib.request.urlopen(address, timeout=timeout) as response:  # noqa: S310 - 用户填的地址
            return response.read(200_000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - 离线或地址失效都不该打断编辑
        return None


def check(feed_url: str, current: str = __version__, timeout: float = 6.0) -> Update | None:
    """有更新就返回它；网络/格式问题一律当作“没有更新”。"""
    address = (feed_url or "").strip()
    if not address:
        return None
    body = _read(address, timeout)
    if body is None:
        return None
    update = parse_feed(body)
    if update is None or not is_newer(update.version, current):
        return None
    return update
