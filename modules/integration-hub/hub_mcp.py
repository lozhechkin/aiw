"""Portable thin read-only MCP stdio server for AIWA Integration Hub.

Pure Python 3.9+ stdlib JSON-RPC 2.0 over newline-delimited stdio (MCP 2024-11-05 / 2025-03-26).
Exposes strictly read-only inspection tools with zero write/mutate capabilities:
  - `integrations_status`
  - `integrations_catalog`
  - `integrations_agents_preview`
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any, Callable, TextIO

from hub_registry import (
    IntegrationRegistryError,
    load_registry,
    probe_integrations,
    render_agents_block,
    resolve_cli_binary,
    scrub_text,
)

SERVER_NAME = "aiwa-integration-hub-mcp"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2024-11-05"
MAX_LINE_BYTES = 1024 * 1024
MAX_RECURSION_DEPTH = 2

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "integrations_status",
        "description": "Inspect all integrations declared in the registry YAML (offline PATH check or optional live read-only health probe).",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "domain": {"type": "string", "description": "Optional domain filter (e.g. mail, calendar, code, llm)."},
                "live": {"type": "boolean", "default": False, "description": "Execute declared read-only health_cmd probes."},
                "timeout": {"type": "integer", "minimum": 2, "maximum": 30, "default": 10},
            },
        },
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
    },
    {
        "name": "integrations_catalog",
        "description": "Return the parsed zero-secret integration catalog, trigger keywords, and domain policies.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "domain": {"type": "string", "description": "Optional domain filter."},
            },
        },
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
    },
    {
        "name": "integrations_agents_preview",
        "description": "Render the deterministic Markdown table block for AGENTS.md / CLAUDE.md without modifying files.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
    },
)

TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


def _strict_int(name: str, val: Any, default: int, low: int, high: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"parameter '{name}' must be an integer between {low} and {high}")
    if not (low <= val <= high):
        raise ValueError(f"parameter '{name}' must be between {low} and {high}")
    return val


def _strict_bool(name: str, val: Any, default: bool) -> bool:
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValueError(f"parameter '{name}' must be a boolean")
    return val


def _strict_str(name: str, val: Any, default: str = "") -> str:
    if val is None:
        return default
    if not isinstance(val, str):
        raise ValueError(f"parameter '{name}' must be a string")
    return val


def _safe_req_id(val: Any) -> str | int | None:
    if val is None or isinstance(val, str):
        return val
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def _reject_unknown_keys(args: dict[str, Any], allowed: frozenset[str]) -> None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise ValueError(f"unexpected parameter(s): {', '.join(extra)}")


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": scrub_text(message, 240)}}


def _tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": bool(is_error),
    }


def check_recursion_depth(env: dict[str, str] | None = None) -> int:
    """Fail-closed recursion guard when nested agent CLIs invoke the MCP server."""
    src = os.environ if env is None else env
    raw = str(src.get("AIWA_HUB_MCP_DEPTH") or "0").strip()
    try:
        depth = int(raw)
    except ValueError as exc:
        raise ValueError("invalid AIWA_HUB_MCP_DEPTH") from exc
    if depth < 0 or depth >= MAX_RECURSION_DEPTH:
        raise PermissionError(f"MCP recursion depth limit exceeded ({depth} >= {MAX_RECURSION_DEPTH})")
    return depth + 1


class PortableHubMcpServer:
    """Stateless fail-closed read-only MCP dispatcher over hub_registry."""

    def __init__(
        self,
        registry_path: Path,
        *,
        resolver: Callable[[str], str | None] = resolve_cli_binary,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self.registry_path = registry_path
        self.resolver = resolver
        self.runner = runner

    def call_tool(self, name: str, raw_args: Any) -> dict[str, Any]:
        if name not in TOOL_NAMES:
            return _tool_result(
                {"ok": False, "error": scrub_text(f"unknown or disallowed tool: {name}", 240)},
                is_error=True,
            )
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return _tool_result({"ok": False, "error": "tool arguments must be an object"}, is_error=True)

        try:
            specs, policies = load_registry(self.registry_path)
            if name == "integrations_status":
                _reject_unknown_keys(args, frozenset({"domain", "live", "timeout"}))
                domain = _strict_str("domain", args.get("domain"), "")
                live = _strict_bool("live", args.get("live"), False)
                timeout = _strict_int("timeout", args.get("timeout"), 10, 2, 30)
                rows = probe_integrations(
                    specs,
                    domain=domain,
                    live=live,
                    timeout=timeout,
                    resolver=self.resolver,
                    runner=self.runner,
                )
                ok = bool(rows) and all(r["status"] in ("available", "ok") for r in rows)
                return _tool_result({"ok": ok, "read_only": True, "live": live, "count": len(rows), "integrations": rows})

            if name == "integrations_catalog":
                _reject_unknown_keys(args, frozenset({"domain"}))
                dom = _strict_str("domain", args.get("domain"), "").strip().lower()
                items = [
                    {
                        "id": s.id,
                        "domain": s.domain,
                        "display_name": s.display_name,
                        "mode": s.mode,
                        "sensitivity_max": s.sensitivity_max,
                        "cli": s.cli,
                        "triggers": list(s.triggers),
                        "auto_include": s.auto_include,
                    }
                    for s in specs
                    if not dom or s.domain == dom
                ]
                return _tool_result({"ok": True, "count": len(items), "domain_policies": policies, "integrations": items})

            _reject_unknown_keys(args, frozenset())
            return _tool_result({"ok": True, "read_only": True, "markdown": render_agents_block(specs, policies)})
        except (IntegrationRegistryError, ValueError, OSError) as exc:
            return _tool_result({"ok": False, "error": scrub_text(str(exc), 240)}, is_error=True)

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            req_id = _safe_req_id(msg.get("id")) if isinstance(msg, dict) else None
            return _jsonrpc_error(req_id, -32600, "Invalid Request")

        method = msg["method"]
        is_notification = "id" not in msg
        raw_id = msg.get("id")
        if not is_notification and raw_id is not None and _safe_req_id(raw_id) is None:
            return _jsonrpc_error(None, -32600, "Invalid Request")
        req_id = _safe_req_id(raw_id)
        params = msg.get("params")

        if is_notification:
            return None
        if method == "initialize":
            req_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = req_proto if isinstance(req_proto, str) and req_proto in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )
        if method == "ping":
            return _jsonrpc_result(req_id, {})
        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": list(TOOLS)})
        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return _jsonrpc_error(req_id, -32602, "Invalid params: expected object with string 'name'")
            return _jsonrpc_result(req_id, self.call_tool(params["name"], params.get("arguments")))
        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def serve_stdio(self, stdin: TextIO, stdout: TextIO) -> int:
        while True:
            raw = stdin.readline(MAX_LINE_BYTES + 1)
            if raw == "":
                break
            if len(raw.encode("utf-8")) > MAX_LINE_BYTES:
                if not raw.endswith("\n"):
                    while True:
                        chunk = stdin.readline(65536)
                        if not chunk or chunk.endswith("\n"):
                            break
                resp = _jsonrpc_error(None, -32600, f"Request exceeds {MAX_LINE_BYTES} byte limit")
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()
                continue
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                resp = _jsonrpc_error(None, -32700, "Parse error")
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                stdout.flush()
        return 0
