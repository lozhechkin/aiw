#!/usr/bin/env python3
"""AIWA Corporate Edition — Loopback OpenAI-Compatible DLP & Policy Proxy.

Binds strictly to loopback (127.0.0.1 / localhost / ::1), enforces pre-flight
secret/DLP scanning, Data-Classification & MCP-elevation routing, and Provider
License/ToS fail-closed guards before forwarding requests to your internal
Corporate LLM Gateway (honoring SSL_CERT_FILE and HTTPS_PROXY) or local Ollama.

Pure Python 3.9+ standard library. Zero telemetry. Never logs prompt content.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import sys
from typing import Any, Callable
import urllib.error
import urllib.request

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import corp_edition as ce  # noqa: E402


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18432
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB
ALLOWED_POST_ENDPOINTS = frozenset({"/v1/chat/completions", "/v1/responses", "/v1/messages"})
ANTHROPIC_DEFAULT_VERSION = "2023-06-01"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append_audit_record(log_path: Path | None, record: dict[str, Any]) -> None:
    """Append metadata-only audit JSONL with 0600 permissions (never logs prompts/secrets)."""
    if log_path is None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(log_path), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        os.write(fd, line)
    finally:
        os.close(fd)


def _resolve_effective_route(
    policy: dict[str, Any],
    mcp_catalog: dict[str, Any] | None,
    *,
    requested_class: str,
    task: str,
    mcp_ids: list[str],
) -> dict[str, Any]:
    """Elevate data class across all requested MCP servers and select compliant route."""
    if not mcp_ids:
        return ce.select_route(policy, data_class=requested_class, task=task, mcp_catalog=mcp_catalog)

    effective = requested_class
    elevated = False
    last_mcp = ""
    for mid in mcp_ids:
        probe = ce.select_route(
            policy,
            data_class=effective,
            task=task,
            mcp_catalog=mcp_catalog,
            require_mcp=mid,
        )
        if not probe["ok"] and str(probe.get("error") or "").startswith("unknown_mcp_server:"):
            return probe
        eff = str(probe.get("effective_class") or effective)
        if eff != requested_class:
            elevated = True
        effective = eff
        last_mcp = mid

    res = ce.select_route(
        policy,
        data_class=effective,
        task=task,
        mcp_catalog=mcp_catalog,
        require_mcp=last_mcp,
    )
    res["requested_class"] = requested_class
    res["mcp_elevated"] = elevated
    return res


def _build_ssl_context(policy: dict[str, Any], env: dict[str, str]) -> ssl.SSLContext:
    net = policy.get("network") if isinstance(policy.get("network"), dict) else {}
    ca_env = str(net.get("ca_bundle_env") or "SSL_CERT_FILE").strip()
    ca_file = (env.get(ca_env) or "").strip()
    if ca_file:
        if not Path(ca_file).is_file():
            raise FileNotFoundError(f"Configured {ca_env} file does not exist: {ca_file}")
        return ssl.create_default_context(cafile=ca_file)
    return ssl.create_default_context()


def _default_forward_upstream(
    target_url: str,
    body_bytes: bytes,
    headers: dict[str, str],
    ssl_ctx: ssl.SSLContext | None,
    timeout_s: float,
) -> tuple[int, str, bytes]:
    req = urllib.request.Request(target_url, data=body_bytes, headers=headers, method="POST")
    handlers: list[Any] = [urllib.request.ProxyHandler()]
    if ssl_ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            ctype = resp.headers.get("Content-Type") or "application/json"
            return int(resp.status), ctype, resp.read()
    except urllib.error.HTTPError as err:
        ctype = (err.headers.get("Content-Type") if err.headers else None) or "application/json"
        payload = err.read() if hasattr(err, "read") else b""
        return int(err.code), ctype, payload


def _default_stream_upstream(
    target_url: str,
    body_bytes: bytes,
    headers: dict[str, str],
    ssl_ctx: ssl.SSLContext | None,
    timeout_s: float,
):
    """Open upstream request and return (status, content_type, iterable_chunks, close_fn)."""
    req = urllib.request.Request(target_url, data=body_bytes, headers=headers, method="POST")
    handlers: list[Any] = [urllib.request.ProxyHandler()]
    if ssl_ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        resp = opener.open(req, timeout=timeout_s)
        ctype = resp.headers.get("Content-Type") or "text/event-stream"

        def _gen():
            try:
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    yield chunk
            finally:
                resp.close()

        return int(resp.status), ctype, _gen()
    except urllib.error.HTTPError as err:
        ctype = (err.headers.get("Content-Type") if err.headers else None) or "application/json"
        payload = err.read() if hasattr(err, "read") else b""
        err.close()
        return int(err.code), ctype, iter([payload] if payload else [])


class CorpProxyServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        policy: dict[str, Any],
        mcp_catalog: dict[str, Any] | None = None,
        default_class: str = "corp-confidential",
        audit_log: Path | None = None,
        dry_run_proxy: bool = False,
        timeout_s: float = 90.0,
        env_provider: Callable[[], dict[str, str]] | None = None,
        forward_fn: Callable[[str, bytes, dict[str, str], ssl.SSLContext | None, float], tuple[int, str, bytes]] | None = None,
        stream_forward_fn: Callable[[str, bytes, dict[str, str], ssl.SSLContext | None, float], tuple[int, str, Any]] | None = None,
    ) -> None:
        host = (server_address[0] or "").strip().lower()
        if host not in ce.LOOPBACK_HOSTS:
            raise ValueError(f"corp_proxy must bind to loopback only, got {host!r}")
        if default_class not in ce.DATA_CLASS_ORDER:
            raise ValueError(f"Invalid default_class: {default_class!r}")
        audit = ce.audit_policy(policy, mcp_catalog)
        if not audit["ok"]:
            raise ValueError(f"Refusing to start with non-compliant policy: {audit['errors']}")

        self.policy = policy
        self.mcp_catalog = mcp_catalog
        self.default_class = default_class
        self.audit_log = audit_log
        self.dry_run_proxy = dry_run_proxy
        self.timeout_s = timeout_s
        self.env_provider = env_provider or (lambda: dict(os.environ))
        self.forward_fn = forward_fn or _default_forward_upstream
        self.stream_forward_fn = stream_forward_fn or _default_stream_upstream
        super().__init__(server_address, _CorpProxyHandler)


class _CorpProxyHandler(BaseHTTPRequestHandler):
    server: CorpProxyServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "aiwa-corp-proxy",
                    "profile": self.server.policy.get("profile", "corp-strict"),
                    "default_class": self.server.default_class,
                    "dry_run_proxy": self.server.dry_run_proxy,
                    "route_count": len(self.server.policy.get("routes") or []),
                },
            )
            return

        if path == "/v1/models":
            models = []
            for r in self.server.policy.get("routes") or []:
                if not isinstance(r, dict) or not bool(r.get("enabled", True)):
                    continue
                models.append(
                    {
                        "id": str(r.get("model") or r.get("id") or ""),
                        "object": "model",
                        "owned_by": f"aiwa-corp:{r.get('tier', 'unknown')}",
                        "route_id": str(r.get("id") or ""),
                        "allowed_classes": list(r.get("allowed_classes") or []),
                    }
                )
            self._send_json(200, {"object": "list", "data": models})
            return

        self._send_json(404, {"error": {"type": "not_found", "message": "Unknown endpoint"}})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in ALLOWED_POST_ENDPOINTS:
            self._send_json(404, {"error": {"type": "not_found", "message": f"Unsupported endpoint: {path}"}})
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": {"type": "invalid_content_length", "message": "Invalid Content-Length"}})
            return

        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(
                413 if length > MAX_BODY_BYTES else 400,
                {"error": {"type": "invalid_body_size", "message": f"Body size must be 1..{MAX_BODY_BYTES} bytes"}},
            )
            return

        raw_body = self.rfile.read(length)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": {"type": "invalid_json", "message": "Request body must be valid JSON"}})
            return
        if not isinstance(body, dict):
            self._send_json(400, {"error": {"type": "invalid_json", "message": "JSON root must be an object"}})
            return

        requested_class = (self.headers.get("X-AIWA-Data-Class") or self.server.default_class).strip().lower()
        if requested_class not in ce.DATA_CLASS_ORDER:
            self._send_json(
                400,
                {"error": {"type": "invalid_data_class", "message": f"Unknown X-AIWA-Data-Class: {requested_class!r}"}},
            )
            return
        task = (self.headers.get("X-AIWA-Task") or "general").strip().lower() or "general"
        mcp_hdr = (self.headers.get("X-AIWA-MCP") or "").strip()
        mcp_ids = [m.strip() for m in mcp_hdr.split(",") if m.strip()]

        # 1. Pre-flight DLP & secret scan (fail-closed, zero raw secret echo)
        dlp_patterns = list((self.server.policy.get("dlp") or {}).get("blocked_patterns") or [])
        dlp_res = ce.scan_text_dlp(json.dumps(body, ensure_ascii=False), dlp_patterns)
        if not dlp_res["ok"]:
            kinds = [f["kind"] for f in dlp_res["findings"]]
            _append_audit_record(
                self.server.audit_log,
                {
                    "ts": _utc_now_iso(),
                    "decision": "blocked_dlp",
                    "http_status": 400,
                    "endpoint": path,
                    "requested_class": requested_class,
                    "effective_class": requested_class,
                    "route_id": "",
                    "tier": "",
                    "dlp_findings": kinds,
                },
            )
            self._send_json(
                400,
                {
                    "error": {
                        "type": "aiwa_dlp_blocked",
                        "message": "Request blocked by pre-flight DLP/secret scanner",
                        "finding_kinds": kinds,
                        "finding_count": dlp_res["finding_count"],
                    }
                },
                {"X-AIWA-DLP": "blocked"},
            )
            return

        # 2. Fail-closed Data-Classification, MCP elevation & Provider ToS routing
        route_res = _resolve_effective_route(
            self.server.policy,
            self.server.mcp_catalog,
            requested_class=requested_class,
            task=task,
            mcp_ids=mcp_ids,
        )
        if not route_res["ok"]:
            _append_audit_record(
                self.server.audit_log,
                {
                    "ts": _utc_now_iso(),
                    "decision": "blocked_policy",
                    "http_status": 403,
                    "endpoint": path,
                    "requested_class": requested_class,
                    "effective_class": str(route_res.get("effective_class") or requested_class),
                    "route_id": "",
                    "tier": "",
                    "error": str(route_res.get("error") or "policy_blocked"),
                },
            )
            self._send_json(
                403,
                {
                    "error": {
                        "type": "aiwa_policy_blocked",
                        "message": str(route_res.get("error") or "no_compliant_route_fail_closed"),
                        "requested_class": requested_class,
                        "effective_class": route_res.get("effective_class"),
                        "mcp_elevated": bool(route_res.get("mcp_elevated", False)),
                        "rejected": route_res.get("rejected", []),
                    }
                },
                {"X-AIWA-DLP": "clean"},
            )
            return

        selected = route_res["selected"]
        effective_class = str(route_res["effective_class"])
        meta_headers = {
            "X-AIWA-Route-Id": selected["id"],
            "X-AIWA-Route-Tier": selected["tier"],
            "X-AIWA-Effective-Class": effective_class,
            "X-AIWA-DLP": "clean",
        }

        # Rewrite model alias to policy-selected compliant model
        forwarded_body = dict(body)
        if selected.get("model"):
            forwarded_body["model"] = selected["model"]
        want_stream = bool(forwarded_body.get("stream", False))
        is_anthropic = path == "/v1/messages"

        if self.server.dry_run_proxy:
            _append_audit_record(
                self.server.audit_log,
                {
                    "ts": _utc_now_iso(),
                    "decision": "dry_run_allow",
                    "http_status": 200,
                    "endpoint": path,
                    "requested_class": requested_class,
                    "effective_class": effective_class,
                    "route_id": selected["id"],
                    "tier": selected["tier"],
                    "stream": want_stream,
                    "dlp_findings": [],
                },
            )
            dry_msg = f"[dry-run] Compliant route {selected['id']} ({selected['tier']}) selected for {effective_class}."
            if want_stream:
                if is_anthropic:
                    ev1 = json.dumps({"type": "message_start", "message": {"id": "msg_aiwa_dry_run", "type": "message", "role": "assistant", "model": forwarded_body.get("model", "")}}, ensure_ascii=False)
                    ev2 = json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": dry_msg}}, ensure_ascii=False)
                    ev3 = json.dumps({"type": "message_stop"}, ensure_ascii=False)
                    sse_bytes = f"event: message_start\ndata: {ev1}\n\nevent: content_block_delta\ndata: {ev2}\n\nevent: message_stop\ndata: {ev3}\n\n".encode("utf-8")
                else:
                    chunk_json = json.dumps(
                        {
                            "id": "chatcmpl-aiwa-dry-run",
                            "object": "chat.completion.chunk",
                            "model": forwarded_body.get("model", ""),
                            "choices": [{"index": 0, "delta": {"role": "assistant", "content": dry_msg}, "finish_reason": "stop"}],
                        },
                        ensure_ascii=False,
                    )
                    sse_bytes = f"data: {chunk_json}\n\ndata: [DONE]\n\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(sse_bytes)))
                self.send_header("Cache-Control", "no-store")
                for k, v in meta_headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(sse_bytes)
                return

            if is_anthropic:
                self._send_json(
                    200,
                    {
                        "id": "msg_aiwa_dry_run",
                        "type": "message",
                        "role": "assistant",
                        "model": forwarded_body.get("model", ""),
                        "aiwa_dry_run": True,
                        "route": selected,
                        "effective_class": effective_class,
                        "mcp_elevated": bool(route_res.get("mcp_elevated", False)),
                        "content": [{"type": "text", "text": dry_msg}],
                        "stop_reason": "end_turn",
                    },
                    meta_headers,
                )
                return

            self._send_json(
                200,
                {
                    "id": "chatcmpl-aiwa-dry-run",
                    "object": "chat.completion",
                    "model": forwarded_body.get("model", ""),
                    "aiwa_dry_run": True,
                    "route": selected,
                    "effective_class": effective_class,
                    "mcp_elevated": bool(route_res.get("mcp_elevated", False)),
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": dry_msg,
                            },
                            "finish_reason": "stop",
                        }
                    ],
                },
                meta_headers,
            )
            return

        # 3. Resolve upstream credentials strictly from policy api_key_env (never forward client key)
        env = self.server.env_provider()
        up_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if want_stream else (self.headers.get("Accept") or "application/json"),
        }
        if is_anthropic:
            up_headers["anthropic-version"] = (self.headers.get("anthropic-version") or ANTHROPIC_DEFAULT_VERSION).strip()
            abeta = (self.headers.get("anthropic-beta") or "").strip()
            if abeta:
                up_headers["anthropic-beta"] = abeta

        # Lookup raw route object to read optional auth_style (bearer | x-api-key | both)
        raw_route = next(
            (r for r in (self.server.policy.get("routes") or []) if isinstance(r, dict) and str(r.get("id") or "") == selected["id"]),
            {},
        )
        auth_style = str(raw_route.get("auth_style") or ("x-api-key" if is_anthropic else "bearer")).strip().lower()

        key_env = str(selected.get("api_key_env") or "").strip()
        if key_env:
            token = (env.get(key_env) or "").strip()
            if not token:
                _append_audit_record(
                    self.server.audit_log,
                    {
                        "ts": _utc_now_iso(),
                        "decision": "missing_gateway_token",
                        "http_status": 503,
                        "endpoint": path,
                        "requested_class": requested_class,
                        "effective_class": effective_class,
                        "route_id": selected["id"],
                        "tier": selected["tier"],
                    },
                )
                self._send_json(
                    503,
                    {
                        "error": {
                            "type": "aiwa_missing_gateway_token",
                            "message": f"Required gateway token env var is unset: {key_env}",
                        }
                    },
                    meta_headers,
                )
                return
            if auth_style == "x-api-key":
                up_headers["x-api-key"] = token
            elif auth_style == "both":
                up_headers["Authorization"] = f"Bearer {token}"
                up_headers["x-api-key"] = token
            else:
                up_headers["Authorization"] = f"Bearer {token}"

        suffix = path[len("/v1") :]  # e.g. /chat/completions or /messages
        base_url = str(selected["gateway_url"]).rstrip("/")
        target_url = f"{base_url}{suffix}"
        encoded_body = json.dumps(forwarded_body, ensure_ascii=False).encode("utf-8")

        if want_stream:
            try:
                ssl_ctx = _build_ssl_context(self.server.policy, env) if target_url.startswith("https://") else None
                status, ctype, chunks = self.server.stream_forward_fn(
                    target_url,
                    encoded_body,
                    up_headers,
                    ssl_ctx,
                    self.server.timeout_s,
                )
            except Exception as exc:
                _append_audit_record(
                    self.server.audit_log,
                    {
                        "ts": _utc_now_iso(),
                        "decision": "upstream_error",
                        "http_status": 502,
                        "endpoint": path,
                        "requested_class": requested_class,
                        "effective_class": effective_class,
                        "route_id": selected["id"],
                        "tier": selected["tier"],
                        "stream": True,
                    },
                )
                self._send_json(
                    502,
                    {"error": {"type": "aiwa_upstream_error", "message": f"Gateway stream failed: {type(exc).__name__}"}},
                    meta_headers,
                )
                return

            _append_audit_record(
                self.server.audit_log,
                {
                    "ts": _utc_now_iso(),
                    "decision": "streamed",
                    "http_status": status,
                    "endpoint": path,
                    "requested_class": requested_class,
                    "effective_class": effective_class,
                    "route_id": selected["id"],
                    "tier": selected["tier"],
                    "stream": True,
                    "dlp_findings": [],
                },
            )
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            for k, v in meta_headers.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                for chunk in chunks:
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True
            return

        try:
            ssl_ctx = _build_ssl_context(self.server.policy, env) if target_url.startswith("https://") else None
            status, ctype, resp_bytes = self.server.forward_fn(
                target_url,
                encoded_body,
                up_headers,
                ssl_ctx,
                self.server.timeout_s,
            )
        except Exception as exc:
            _append_audit_record(
                self.server.audit_log,
                {
                    "ts": _utc_now_iso(),
                    "decision": "upstream_error",
                    "http_status": 502,
                    "endpoint": path,
                    "requested_class": requested_class,
                    "effective_class": effective_class,
                    "route_id": selected["id"],
                    "tier": selected["tier"],
                },
            )
            self._send_json(
                502,
                {"error": {"type": "aiwa_upstream_error", "message": f"Gateway request failed: {type(exc).__name__}"}},
                meta_headers,
            )
            return

        _append_audit_record(
            self.server.audit_log,
            {
                "ts": _utc_now_iso(),
                "decision": "forwarded",
                "http_status": status,
                "endpoint": path,
                "requested_class": requested_class,
                "effective_class": effective_class,
                "route_id": selected["id"],
                "tier": selected["tier"],
                "dlp_findings": [],
            },
        )
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(resp_bytes)))
        self.send_header("Cache-Control", "no-store")
        for k, v in meta_headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(resp_bytes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AIWA Corporate Edition — Loopback OpenAI-Compatible DLP & Policy Proxy")
    ap.add_argument("policy_file", help="Path to corp-policy.json")
    ap.add_argument("--mcp-catalog", default="", help="Optional path to corp-mcp.json")
    ap.add_argument("--host", default=DEFAULT_HOST, help="Loopback bind host only (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Local port (default: {DEFAULT_PORT})")
    ap.add_argument(
        "--default-class",
        default="corp-confidential",
        choices=tuple(ce.DATA_CLASS_ORDER.keys()),
        help="Default data class when X-AIWA-Data-Class header is omitted (default: corp-confidential)",
    )
    ap.add_argument("--audit-log", default="", help="Optional metadata-only 0600 JSONL audit log path")
    ap.add_argument("--dry-run-proxy", action="store_true", help="Evaluate DLP + routing locally without calling upstream")
    ap.add_argument("--timeout", type=float, default=90.0, help="Upstream request timeout in seconds")
    args = ap.parse_args(argv)

    policy = ce._load_json_doc(Path(args.policy_file))
    mcp = ce._load_json_doc(Path(args.mcp_catalog)) if args.mcp_catalog else None
    audit_path = Path(args.audit_log) if args.audit_log else None

    server = CorpProxyServer(
        (args.host, args.port),
        policy=policy,
        mcp_catalog=mcp,
        default_class=args.default_class,
        audit_log=audit_path,
        dry_run_proxy=bool(args.dry_run_proxy),
        timeout_s=float(args.timeout),
    )
    print(
        json.dumps(
            {
                "ok": True,
                "listening": f"http://{args.host}:{server.server_address[1]}/v1",
                "default_class": args.default_class,
                "dry_run_proxy": bool(args.dry_run_proxy),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
