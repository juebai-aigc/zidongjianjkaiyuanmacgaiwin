"""MCP bridge: agents (Claude, ChatGPT, Codex…) edit the open project.

Port of Editroom/MCP (MCPServer + MCPBridge). The window owns the project, so a
threaded localhost socket relays JSON-RPC into the GUI thread; `editroom.mcp_server`
is the stdio shim an agent launches.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import secrets
import socketserver
import tempfile
import threading
from pathlib import Path
from typing import Callable

from . import actions, magic
from .model import Project

PROTOCOL_VERSION = "2024-11-05"
ENDPOINT = Path(tempfile.gettempdir()) / "editroom-bridge.json"

INSTRUCTIONS = (
    "Editroom 已连接。每次 tools/call 都会直接修改打开的项目，并作为一步可撤销的编辑。"
    "先用 get_project 看清工程，再动手；改动前可以再读一次确认。"
)

# Tools the window itself answers (export, saving, playback, undo, frames):
# their results depend on the GUI, so the Bridge hands them to a host object.
HOST_TOOLS: list[dict] = [
    {
        "name": "export",
        "description": (
            "把成片导出到文件，在后台进行（export_status 看进度，或给 wait 等它完成）。"
            "文件放在上次导出的文件夹（否则项目旁边，否则视频文件夹）；不会覆盖已有文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "文件名，不带扩展名（默认用项目名）。"},
                "format": {"type": "string", "enum": ["video", "audio"], "description": "MP4，或只有声音的 WAV（默认 video）。"},
                "height": {"type": "integer", "description": "输出高度（像素），例如 720、1080、2160。"},
                "codec": {"type": "string", "enum": ["h264", "hevc"]},
                "quality": {"type": "string", "enum": ["high", "web"]},
                "include_audio": {"type": "boolean", "description": "默认 true。"},
                "loudness": {"type": "number", "description": "响度目标（LUFS），-40…-5，例如 -14；不给就保持原电平。"},
                "range_only": {"type": "boolean", "description": "只导出入点/出点之间（见 set_range）。"},
                "wait": {"type": "boolean", "description": "等到导出结束（最多约 4 分钟）再返回。"},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "export_status",
        "description": "由 Editroom 或 agent 发起的导出：文件与排队、进行中、完成或失败。",
        "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "save_project",
        "description": "把项目保存到它自己的文件；从没保存过的项目需要人来选位置。",
        "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "playback",
        "description": "播放、暂停或移动播放头。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["play", "pause", "seek"]},
                "time": {"type": "number", "description": "seek 用，秒。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "history",
        "description": "撤销或重做上一步改动（每次工具调用算一步）。",
        "inputSchema": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["undo", "redo"]}},
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_frame",
        "description": "看一眼时间线上某个时间的画面（默认播放头），长边 640 像素。",
        "inputSchema": {
            "type": "object",
            "properties": {"time": {"type": "number", "description": "秒。"}},
            "required": [],
            "additionalProperties": False,
        },
    },
]

HOST_NAMES = {tool["name"] for tool in HOST_TOOLS}


def host_tool_specs() -> list[dict]:
    return list(HOST_TOOLS)


def endpoint(path: Path = ENDPOINT) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Bridge:
    """Turns MCP JSON-RPC messages into edits on the open project."""

    def __init__(
        self,
        get_project: Callable[[], Project | None],
        on_write: Callable[[], None] | None = None,
        host=None,
    ) -> None:
        self._get_project = get_project
        self._on_write = on_write
        self._host = host

    def _project(self) -> Project:
        project = self._get_project()
        if project is None:
            raise actions.ToolError("现在没有打开的项目。")
        return project

    def handle(self, message: dict) -> dict | None:
        method = str(message.get("method") or "")
        identifier = message.get("id")
        if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
            return None
        if method == "initialize":
            return self._ok(
                identifier,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "editroom", "version": "1.0"},
                    "instructions": INSTRUCTIONS,
                },
            )
        if method == "ping":
            return self._ok(identifier, {})
        if method == "tools/list":
            specs = actions.tool_specs() + [_magic_spec()]
            if self._host is not None:
                specs += host_tool_specs()
            return self._ok(identifier, {"tools": specs})
        if method == "tools/call":
            params = message.get("params") or {}
            return self._call(identifier, str(params.get("name") or ""), params.get("arguments") or {})
        return self._error(identifier, -32601, f"不支持的方法 {method}")

    def _call(self, identifier, name: str, arguments: dict) -> dict:
        try:
            project = self._project()
            if self._host is not None and name in HOST_NAMES:
                payload = self._host.call_tool(name, arguments)
                if isinstance(payload, dict) and "__image__" in payload:
                    return self._ok(identifier, _image_content(payload))
                return self._ok(identifier, _content(payload))
            if name == "magic":
                text = str(arguments.get("text") or "")
                plan = magic.plan(project, text)
                if plan.empty:
                    return self._ok(identifier, _content(plan.reply, True))
                self._checkpoint()
                notes = magic.apply(project, plan)
                return self._ok(identifier, _content(plan.reply + "\n" + "\n".join(notes)))
            if name not in actions.TOOLS:
                raise actions.ToolError(f"未知工具 {name}")
            if actions.is_write(name):
                self._checkpoint()
            result = actions.call_tool(project, name, arguments)
            if isinstance(result, dict) and "__image__" in result:
                return self._ok(identifier, _image_content(result))
            return self._ok(identifier, _content(result))
        except actions.ToolError as error:
            return self._ok(identifier, _content(str(error), True))
        except ValueError as error:
            return self._ok(identifier, _content(str(error), True))
        except Exception as error:  # noqa: BLE001 - reported to the agent
            return self._error(identifier, -32603, f"{type(error).__name__}: {error}")

    def _checkpoint(self) -> None:
        if self._on_write is not None:
            self._on_write()

    @staticmethod
    def _ok(identifier, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": identifier, "result": result}

    @staticmethod
    def _error(identifier, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}


def _content(payload, error: bool = False) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _image_content(payload: dict) -> dict:
    """A host result carrying a picture: base64 JPEG plus an optional caption."""
    path = Path(str(payload.get("__image__") or ""))
    caption = str(payload.get("__text__") or "")
    try:
        data = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as error:
        return {"content": [{"type": "text", "text": f"取帧失败：{error}"}], "isError": True}
    content: list[dict] = [{"type": "image", "data": data, "mimeType": "image/jpeg"}]
    if caption:
        content.append({"type": "text", "text": caption})
    return {"content": content, "isError": False}


def _magic_spec() -> dict:
    return {
        "name": "magic",
        "description": "用一句自然语言描述剪辑意图（例如“每 3 秒切一刀，然后全部加叠化”）。",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        bridge: GuiBridge = self.server.bridge  # type: ignore[attr-defined]
        line = self.rfile.readline()
        if not line:
            return
        try:
            payload = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            self._reply({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "无法解析请求"}})
            return
        if payload.get("token") != bridge.token:
            self._reply({"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": -32001, "message": "令牌无效"}})
            return
        self._reply(bridge.submit(payload))

    def _reply(self, response: dict) -> None:
        self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class GuiBridge:
    """The window's side: accepts requests off-thread, answers on the GUI thread."""

    def __init__(self) -> None:
        self.token = secrets.token_hex(16)
        self.port = 0
        self._requests: queue.Queue = queue.Queue()
        self._results: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._server: _Server | None = None

    def start(self, path: Path = ENDPOINT) -> int:
        server = _Server(("127.0.0.1", 0), _Handler)
        server.bridge = self  # type: ignore[attr-defined]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server
        self.port = int(server.server_address[1])
        path.write_text(
            json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()}),
            encoding="utf-8",
        )
        return self.port

    def stop(self, path: Path = ENDPOINT) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    def submit(self, payload: dict) -> dict:
        """Call from a socket thread: hands the request to the GUI and waits."""
        key = secrets.token_hex(8)
        entry = {"event": threading.Event(), "response": None}
        with self._lock:
            self._results[key] = entry
        self._requests.put((key, payload))
        if not entry["event"].wait(120):
            with self._lock:
                self._results.pop(key, None)
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "error": {"code": -32000, "message": "主程序没有响应"},
            }
        with self._lock:
            self._results.pop(key, None)
        return entry["response"] or {
            "jsonrpc": "2.0",
            "id": payload.get("id"),
            "error": {"code": -32603, "message": "没有结果"},
        }

    def drain(self, execute: Callable[[dict], dict]) -> int:
        """Call on the GUI thread: run every queued request, then wake the sender."""
        handled = 0
        while True:
            try:
                key, payload = self._requests.get_nowait()
            except queue.Empty:
                return handled
            try:
                response = execute(payload)
            except Exception as error:  # noqa: BLE001 - returned to the agent
                response = {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "error": {"code": -32603, "message": f"{type(error).__name__}: {error}"},
                }
            with self._lock:
                entry = self._results.get(key)
                if entry is not None:
                    entry["response"] = response
                    entry["event"].set()
            handled += 1


def send(port: int, token: str, payload: dict, timeout: float = 120.0) -> dict:
    """One request/response round trip (used by the stdio shim and by tests)."""
    import socket

    body = json.dumps({**payload, "token": token}, ensure_ascii=False) + "\n"
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as connection:
        connection.sendall(body.encode("utf-8"))
        reader = connection.makefile("rb")
        line = reader.readline()
    if not line:
        raise OSError("Editroom 没有回应")
    return json.loads(line.decode("utf-8", "replace"))
