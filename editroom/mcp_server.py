"""stdio MCP server — `python -m editroom.mcp_server`.

Claude Desktop / Codex launch this; it forwards tool calls to the Editroom
window that is already open (see editroom.bridge).
"""

from __future__ import annotations

import json
import sys

from . import bridge


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(message: dict, local: bridge.Bridge) -> dict | None:
    method = str(message.get("method") or "")
    if method != "tools/call":
        return local.handle(message)
    endpoint = bridge.endpoint()
    if not endpoint.get("port"):
        return {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {"code": -32000, "message": "Editroom 没有运行：请先打开应用。"},
        }
    try:
        return bridge.send(int(endpoint["port"]), str(endpoint["token"]), message)
    except OSError as error:
        return {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {"code": -32000, "message": f"无法连接 Editroom：{error}"},
        }


def main() -> int:
    local = bridge.Bridge(lambda: None)
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except ValueError:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "无法解析请求"}})
            continue
        response = handle(message, local)
        if response is not None:
            _write(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
