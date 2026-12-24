"""What's said in a file, heard on this machine with faster-whisper when it's installed
(port of Editroom/Engine/Transcripts.swift).

Sentences, the pauses between them, and every word when asked. Cached on disk, so a file
is only heard once. Speech recognition is optional: without faster-whisper the agent is told
what to install.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from .captions import CaptionError, clean_text, whisper_source

PAUSE = 0.4  # a gap this long between sentences is worth cutting


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "editroom-transcripts"


def _cache_path(source: Path, words: bool, hint: str = "") -> Path:
    try:
        stat = source.stat()
        stamp = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        stamp = "0"
    tag = hashlib.sha1(hint.encode("utf-8", "replace")).hexdigest()[:8] if hint else "plain"
    raw = f"{source.resolve()}|{stamp}|{'words' if words else 'sentences'}|{tag}"
    return cache_dir() / f"{hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:20]}.json"


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def pauses(sentences: list[dict], minimum: float = PAUSE) -> list[dict]:
    """The quiet stretches between sentences: where a cut would not lose a word."""
    found: list[dict] = []
    for earlier, later in zip(sentences, sentences[1:]):
        gap = float(later["start"]) - float(earlier["end"])
        if gap >= minimum:
            found.append(
                {
                    "start": round(float(earlier["end"]), 3),
                    "end": round(float(later["start"]), 3),
                    "length": round(gap, 3),
                }
            )
    return found


def cached(path: str | Path, words: bool = False, hint: str = "") -> dict | None:
    """What was already heard from this file, if anything: never starts a transcription."""
    source = Path(path) if path else None
    if source is None or not source.is_file():
        return None
    cache = _cache_path(source, words, hint)
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("sentences") else None


def hear(path: str | Path, words: bool = False, hint: str = "") -> dict:
    """The file as sentences (`words` too, when asked), read from the cache when possible.

    hint 是门店档案里的专有名词：转写前当热词喂进去，专有名词不容易再听错。
    """
    source = Path(path) if path else None
    if source is None or not source.is_file():
        raise CaptionError("素材文件不存在。")
    cache = _cache_path(source, words, hint)
    try:
        if cache.is_file():
            data = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("sentences"):
                return data
    except (OSError, ValueError):
        pass
    sentences, spoken = _listen(source, words, hint)
    data = {"sentences": sentences, "words": spoken, "pauses": pauses(sentences)}
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return data


def _listen(source: Path, words: bool, hint: str = "") -> tuple[list[dict], list[dict]]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as error:
        raise CaptionError(
            "自动转写需要先安装 faster-whisper（pip install faster-whisper）；"
            "也可以直接导入 SRT / VTT 字幕文件。"
        ) from error
    model = WhisperModel(whisper_source(), device="cpu", compute_type="int8")
    extra: dict = {}
    words_hint = (hint or "").strip()[:160]
    if words_hint:  # 门店专有名词当热词，先把「四楼」「套餐名」这类词框住
        extra["initial_prompt"] = f"探店短视频中文口播，可能出现的专有名词：{words_hint}"
        extra["hotwords"] = words_hint
    try:
        segments, _info = model.transcribe(
            str(source), word_timestamps=words, vad_filter=True, **extra
        )
    except TypeError:  # 老版本 faster-whisper 没有 hotwords
        extra.pop("hotwords", None)
        segments, _info = model.transcribe(
            str(source), word_timestamps=words, vad_filter=True, **extra
        )
    sentences: list[dict] = []
    spoken: list[dict] = []
    for segment in segments:
        text = clean_text(segment.text)
        if not text:
            continue
        sentences.append(
            {
                "start": round(float(segment.start), 3),
                "end": round(float(segment.end), 3),
                "text": text,
            }
        )
        if words:
            for word in getattr(segment, "words", None) or []:
                spoken.append(
                    {
                        "start": round(float(word.start), 3),
                        "end": round(float(word.end), 3),
                        "word": str(word.word).strip(),
                    }
                )
    return sentences, spoken
