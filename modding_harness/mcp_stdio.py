"""A minimal Model Context Protocol server over stdio, standard library only.

MCP's stdio transport is JSON-RPC 2.0 with one message per line on stdin/stdout (UTF-8, no embedded newlines).
A server only needs four methods to offer tools: `initialize`, `tools/list`, `tools/call` and `ping`; notifications
(no `id`) are never answered. Anything else that carries an `id` gets "method not found", and a line that is not JSON
gets a parse error, so a host never waits on a request this server ignored.

stdout carries protocol messages ONLY: any other byte there corrupts the host's reader. Nothing here prints, and a
tool's unexpected exception becomes a tool error result (`isError`), never a crash, so one bad call does not end the
session's server.
"""
from __future__ import annotations

import json
import sys

VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")     # newest first; the client's choice is echoed if known
MAX_LINE = 1024 * 1024                                       # bytes of one request read at all


def _reply(stdout, message) -> None:
    stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    stdout.flush()


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def run(server_info, tools, call, on_initialize=None, refused=(), stdin=None, stdout=None) -> int:
    """Serve until stdin closes. `call(name, arguments)` returns the result text or raises; an exception of a type in
    `refused` is shown to the model as written, any other as "internal error". `on_initialize(params)` may return
    instructions for the host to give the model."""
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer
    names = {t["name"] for t in tools}
    while True:
        line = stdin.readline(MAX_LINE + 1)
        if not line:
            return 0
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):              # drain the rest of an oversized line
                line = stdin.readline(MAX_LINE)
            _reply(stdout, _error(None, -32600, "request too large"))
            continue
        if not line.strip():
            continue
        try:
            msg = json.loads(line.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            _reply(stdout, _error(None, -32700, "parse error"))
            continue
        if not isinstance(msg, dict):
            _reply(stdout, _error(None, -32600, "invalid request"))
            continue
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params")
        if "id" not in msg:                                      # a notification: never answered
            continue
        if method == "initialize":
            params = params if isinstance(params, dict) else {}
            asked = params.get("protocolVersion")
            result = {"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                      "capabilities": {"tools": {"listChanged": False}}, "serverInfo": dict(server_info)}
            if on_initialize is not None:
                try:
                    text = on_initialize(params)
                except Exception as exc:                         # noqa: BLE001 -- the session still gets its tools
                    text = "This server could not finish starting: {}".format(type(exc).__name__)
                if text:
                    result["instructions"] = text
            _reply(stdout, {"jsonrpc": "2.0", "id": rid, "result": result})
        elif method == "ping":
            _reply(stdout, {"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "tools/list":
            _reply(stdout, {"jsonrpc": "2.0", "id": rid, "result": {"tools": list(tools)}})
        elif method == "tools/call":
            params = params if isinstance(params, dict) else {}
            name, args = params.get("name"), params.get("arguments", {})
            if args is None:
                args = {}
            if name not in names or not isinstance(args, dict):
                _reply(stdout, _error(rid, -32602, "unknown tool or arguments that are not an object"))
                continue
            try:
                text, failed = str(call(name, args)), False
            except refused as exc:                               # noqa: B030 -- a tuple of exception types
                text, failed = str(exc), True
            except Exception as exc:                             # noqa: BLE001 -- one bad call must not end the server
                text, failed = "internal error ({})".format(type(exc).__name__), True
            _reply(stdout, {"jsonrpc": "2.0", "id": rid,
                            "result": {"content": [{"type": "text", "text": text}], "isError": failed}})
        else:
            _reply(stdout, _error(rid, -32601, "method not found: {}".format(method)))
