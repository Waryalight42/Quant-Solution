"""Bounded, serial MCP stdio server. One process serves one trusted local client."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from typing import BinaryIO

from ..documents.library import local_file
from ..project import Project, encode
from .tools import DEFAULT, MAX_BYTES, NAMES, InvalidObject, Tools, decode

VERSIONS = ("2025-11-25", "2025-06-18")
MAX_REQUESTS = 4096


def _error(identifier: int | str | None, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}


def _result(identifier: int | str, data: dict) -> dict:
    return {"jsonrpc": "2.0", "id": identifier, "result": data}


def _initialize(params: dict) -> dict:
    info = params.get("clientInfo")
    requested = params.get("protocolVersion")
    if (
        params.keys() != {"protocolVersion", "capabilities", "clientInfo"}
        or type(requested) is not str
        or not 1 <= len(requested) <= 64
        or type(params["capabilities"]) is not dict
        or type(info) is not dict
        or any(
            type(info.get(k)) is not str or not 1 <= len(info[k]) <= 256
            for k in ("name", "version")
        )
    ):
        raise ValueError("Invalid initialization")
    return {
        "protocolVersion": requested if requested in VERSIONS else VERSIONS[0],
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "quant-solution", "version": "0.1.0"},
    }


class _Session:
    def __init__(self, tools: Tools):
        self.tools = tools
        self.seen: set[int | str] = set()
        self.phase = "new"

    def request(self, packet: dict) -> dict | None:
        method = packet.get("method")
        if (
            packet.get("jsonrpc") != "2.0"
            or type(method) is not str
            or not method
            or packet.keys() - {"jsonrpc", "method", "params", "id"}
        ):
            return _error(None, -32600, "Invalid request")
        params = packet.get("params", {})
        valid = type(params) is dict and type(params.get("_meta", {})) is dict
        if valid:
            params = {k: v for k, v in params.items() if k != "_meta"}
        if "id" not in packet:
            # A notification cannot run a tool, even when a client uses a request method.
            if (
                valid
                and self.phase == "starting"
                and method == "notifications/initialized"
                and not params
            ):
                self.phase = "ready"
            return None
        identifier = packet["id"]
        if type(identifier) is not int and not (
            type(identifier) is str and len(identifier) <= 128 and identifier.isprintable()
        ):
            return _error(None, -32600, "Invalid request id")
        if identifier in self.seen:
            return _error(identifier, -32600, "Duplicate request id")
        self.seen.add(identifier)
        if not valid:
            return _error(identifier, -32602, "Invalid params")
        if method == "ping" and not params:
            return _result(identifier, {})
        if method == "initialize" and self.phase == "new":
            try:
                result = _initialize(params)
            except ValueError:
                return _error(identifier, -32602, "Invalid params")
            self.phase = "starting"
            return _result(identifier, result)
        if self.phase != "ready" or method == "initialize":
            return _error(identifier, -32600, "Invalid initialization state")
        if method == "tools/list" and not params:
            return _result(identifier, {"tools": self.tools.list_tools()})
        if method not in ("tools/list", "tools/call", "ping"):
            return _error(identifier, -32601, "Method not found")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if (
            method != "tools/call"
            or params.keys() - {"name", "arguments"}
            or type(name) is not str
            or name not in self.tools.allow
            or type(arguments) is not dict
        ):
            return _error(identifier, -32602, "Invalid params")
        try:
            data = self.tools.call_for_model(name, arguments)
        except (ValueError, PermissionError):
            return _result(
                identifier,
                {
                    "isError": True,
                    "content": [{"type": "text", "text": "Invalid arguments or unavailable data."}],
                },
            )
        except Exception:  # noqa: BLE001 - no local exception may cross the protocol boundary
            return _error(identifier, -32603, "Internal error")
        return _result(
            identifier,
            {
                "isError": False,
                "content": [{"type": "text", "text": encode(data)}],
                "structuredContent": data,
            },
        )


def serve(tools: Tools, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
    """Process newline-delimited JSON until EOF, an oversized frame, or the request cap."""
    source = sys.stdin.buffer if stdin is None else stdin
    sink = sys.stdout.buffer if stdout is None else stdout
    session = _Session(tools)
    remaining = MAX_REQUESTS
    while remaining > 0:
        raw = source.readline(MAX_BYTES + 2)
        if not raw:
            return
        remaining -= 1
        frame = raw.removesuffix(b"\n").removesuffix(b"\r")
        oversized = len(frame) > MAX_BYTES
        reply: dict | None
        try:
            packet = decode(frame)
        except InvalidObject:
            reply = _error(None, -32600, "Invalid request")
        except ValueError:
            reply = _error(None, -32700, "Parse error")
        else:
            phase = session.phase
            reply = session.request(packet)
            # Exempt the one required handshake notification, never duplicates,
            # invalid inputs or other notifications. This transition occurs once.
            if phase == "starting" and session.phase == "ready":
                remaining += 1
        if reply is not None:
            sink.write(encode(reply).encode() + b"\n")
            sink.flush()
        if oversized:
            return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="Existing initialized local project directory")
    parser.add_argument("--allow", action="append", choices=sorted(NAMES), help="Repeat per tool")
    parser.add_argument("--job", action="append", default=[], help="Repeat per permitted job ID")
    args = parser.parse_args()
    try:
        project = Project(local_file(args.project)) if args.project is not None else None
        tools = Tools(project, frozenset(args.allow or DEFAULT), frozenset(args.job))
    except (OSError, ValueError, sqlite3.Error):
        parser.error("Invalid tool configuration or local project")
    serve(tools)


if __name__ == "__main__":
    main()
