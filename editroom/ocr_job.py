"""OCR 子进程：按时间点抽帧、识别画面底部字幕，把结果写成 JSON。

单独一个进程跑：RapidOCR / onnxruntime 在个别机器上会卡住初始化，
外面套超时杀掉也只影响字幕校准，不会拖住整条成片。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        return 2
    video = argv[1]
    target = Path(argv[2])
    times = []
    for item in argv[3:]:
        try:
            times.append(float(item))
        except ValueError:
            continue
    from . import ocr

    rows = [{"t": at, "text": ocr.caption_line(video, at)} for at in times]
    target.write_text(json.dumps({"lines": rows}, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
