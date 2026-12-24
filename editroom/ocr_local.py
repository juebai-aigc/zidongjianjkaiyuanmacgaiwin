# -*- coding: utf-8 -*-
"""本地 OCR 适配器：RapidOCR (ONNX Runtime CPU)，中文/数字/价格。"""
from pathlib import Path
import json

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR()
    return _ENGINE


def ocr_image(path, timestamp_s=None, frame_id=None):
    """返回 {frame_id,timestamp_s,image_sha256,items:[{text,confidence,bbox}]}"""
    import hashlib
    p = Path(path)
    result, elapse = _engine()(str(p))
    items = []
    for line in (result or []):
        box, text, score = line[0], line[1], line[2]
        items.append({"text": text, "confidence": round(float(score or 0.0), 3),
                      "bbox": [[int(x), int(y)] for x, y in box]})
    return {"frame_id": frame_id or p.stem, "timestamp_s": timestamp_s,
            "image_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "items": items,
            "elapsed_s": round(float(sum(x for x in elapse if isinstance(x, (int, float)))) if isinstance(elapse, (list, tuple)) else float(elapse or 0.0), 2),
            "model_id": "rapidocr_onnxruntime 1.4.4"}
