"""整库交付出片的命令行入口：界面开子进程跑这一批，Qt 线程只管读进度。

用法：python -m editroom.delivery_job 作业.json
作业.json：{"assets": [{"name": 文件名, "path": 素材路径}], "folder": 导出目录,
           "seconds": 成片秒数或 null, "remote": 云端纠错配置或 null,
           "script": 口播原稿（有就按原稿校准错字，没有留空）,
           "store": 门店档案 id（assets/stores 里的一家门店，留空按文件名/口播自动匹配）}

每处理一条往 stdout 打一行 tab 分隔的事件（其余日志父进程忽略）：
  START  序号  总数  文件名
  DONE   成片路径  {"summary": 摘要, "failed": [未达标项]}
  FAIL   文件名  {"error": 原因}
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("FAIL\t-\t" + json.dumps({"error": "缺少作业文件"}), flush=True)
        return 2
    job = json.loads(Path(argv[1]).read_text(encoding="utf-8-sig"))
    from . import delivery

    assets = list(job.get("assets") or [])
    folder = Path(job.get("folder") or ".")
    remote = job.get("remote") or None
    seconds = job.get("seconds")
    script = str(job.get("script") or "")
    store = str(job.get("store") or "")
    for index, asset in enumerate(assets):
        path = str(asset.get("path") or "")
        name = str(asset.get("name") or Path(path).name)
        print(f"START\t{index + 1}\t{len(assets)}\t{name}", flush=True)
        target = folder / f"{Path(path).stem}_成片.mp4"
        try:
            report = delivery.deliver(
                path, target, seconds=seconds, remote=remote, script=script, store=store,
                omit_sentences=tuple(asset.get('omit_sentences') or ())
            )
        except Exception as error:  # noqa: BLE001 - 一条失败不该拖住整批
            print(f"FAIL\t{name}\t" + json.dumps({"error": str(error)}, ensure_ascii=False), flush=True)
            continue
        failed = [label for label, ok, _value in report.checks if not ok]
        print(
            f"DONE\t{target}\t"
            + json.dumps({"summary": report.summary(), "failed": failed}, ensure_ascii=False),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
