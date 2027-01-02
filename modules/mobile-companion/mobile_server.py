#!/usr/bin/env python3
"""AIWA Mobile Companion Server — Open-Source Bring-Your-Own-Server bridge (Protocol v1).

Zero third-party dependencies (Python 3.9+ stdlib only):
- Serves AIWA Mobile Protocol v1 over localhost (expose via Tailscale, Cloudflare Tunnel, or LAN)
- Fail-closed token authentication (`X-AIWA-Mobile-Token` or `Authorization: Bearer ...`, >= 24 chars)
- Dynamic `/api/mobile/v1/capabilities` discovery (`today`, `voice`, `capture`, `decisions`, `wiki`, `plugins`)
- Idempotent `00 Inbox` capture with secret rejection, offline Markdown wiki snapshot (stripping `access:` lines),
  and static HTML5 workspace plugin manifest listing
- `pair` command generates a 0600 token and prints an `aiwa://pair?url=...&token=...` URI
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from typing import Any
import urllib.parse

PROTOCOL_VERSION = 1
MIN_TOKEN_LEN = 24
MAX_CAPTURE_BYTES = 1024 * 1024
MAX_WIKI_PAGES = 2000
MAX_PAGE_BYTES = 128 * 1024

SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
)

ACCESS_FIELD_RE = re.compile(r"(?im)^\s*access\s*:.*$")
TASK_LINE_RE = re.compile(r"^\s*-\s*\[\s*\]\s+(.*)$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def contains_secret(text: str) -> bool:
    for pat in SECRET_PATTERNS:
        if pat.search(text or ""):
            return True
    return False


def strip_wiki_access_fields(md_text: str) -> str:
    """Remove `access:` metadata lines (including multiline blocks across blank lines) and secret-like lines."""
    out_lines: list[str] = []
    skip_access_indent: int | None = None
    for line in (md_text or "").splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        if skip_access_indent is not None:
            if stripped == "":
                continue
            if stripped == "---":
                skip_access_indent = None
            elif indent > skip_access_indent or stripped.startswith("- "):
                continue
            else:
                skip_access_indent = None
        if ACCESS_FIELD_RE.match(line):
            skip_access_indent = indent
            continue
        if contains_secret(line):
            out_lines.append("[REDACTED]")
            continue
        out_lines.append(line)
    return "\n".join(out_lines).strip()


def _safe_is_file(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_file()
    except OSError:
        return False


def _safe_is_dir(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def ensure_token_file(token_path: Path) -> str:
    """Load existing token or create a 32-byte cryptographically random token with 0600 permissions."""
    if token_path.is_symlink():
        raise ValueError(f"Refusing symlink token path: {token_path}")
    if token_path.is_file():
        tok = token_path.read_text(encoding="utf-8").strip()
        if len(tok) >= MIN_TOKEN_LEN:
            return tok
    token_path.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(str(token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (tok + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(token_path, 0o600)
    return tok


def build_pairing_uri(public_url: str, token: str) -> str:
    clean = public_url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("public_url must be an https:// URL")
    if len(token.strip()) < MIN_TOKEN_LEN:
        raise ValueError(f"token must be at least {MIN_TOKEN_LEN} characters")
    qs = urllib.parse.urlencode({"url": clean, "token": token.strip()})
    return f"aiwa://pair?{qs}"


class WorkspaceMobileBackend:
    """File-backed AIWA Mobile Protocol v1 engine over a standard AIWA workspace."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        token: str,
        wiki_dir: Path | None = None,
        plugins_dir: Path | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.token = (token or "").strip()
        self.wiki_dir = wiki_dir.resolve() if wiki_dir is not None else None
        self.plugins_dir = plugins_dir.resolve() if plugins_dir is not None else None
        self.inbox_dir = self.workspace_root / "00 Inbox"
        self.state_dir = self.workspace_root / ".aiwa-mobile-state"

    def is_authorized(self, headers: dict[str, str]) -> bool:
        if len(self.token) < MIN_TOKEN_LEN:
            return False
        lowered = {k.lower(): (v or "").strip() for k, v in headers.items()}
        cand = lowered.get("x-aiwa-mobile-token", "")
        if not cand:
            auth = lowered.get("authorization", "")
            if auth.lower().startswith("bearer "):
                cand = auth[7:].strip()
        if not cand:
            return False
        return hmac.compare_digest(cand.encode("utf-8"), self.token.encode("utf-8"))

    def list_plugins(self) -> list[dict[str, Any]]:
        if self.plugins_dir is None or not _safe_is_dir(self.plugins_dir):
            return []
        plugins: list[dict[str, Any]] = []
        for entry in sorted(self.plugins_dir.iterdir()):
            if not _safe_is_dir(entry):
                continue
            mf = entry / "manifest.json"
            if not _safe_is_file(mf):
                continue
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            pid = str(data.get("id") or entry.name).strip()
            title = str(data.get("title") or pid).strip()
            version = str(data.get("version") or "0.1.0").strip()
            entry_file = str(data.get("entry") or "index.html").strip().lstrip("/")
            if not pid or ".." in entry_file or "/" in pid:
                continue
            idx_path = (entry / entry_file).resolve()
            if not str(idx_path).startswith(str(entry.resolve())) or not _safe_is_file(idx_path):
                continue
            digest = hashlib.sha256(idx_path.read_bytes()).hexdigest()
            plugins.append(
                {
                    "id": pid,
                    "title": title,
                    "version": version,
                    "offline": bool(data.get("offline", True)),
                    "entry_url": f"/api/mobile/v1/plugins/{urllib.parse.quote(pid)}/{urllib.parse.quote(entry_file)}",
                    "sha256": digest,
                }
            )
        return plugins

    def get_capabilities(self) -> tuple[int, dict[str, Any]]:
        modules = ["today", "voice", "capture", "decisions"]
        if self.wiki_dir is not None and _safe_is_dir(self.wiki_dir):
            modules.append("wiki")
        plugins = self.list_plugins()
        if plugins:
            modules.append("plugins")
        return 200, {
            "ok": True,
            "schema": "aiwa.mobile.capabilities.v1",
            "protocol_version": PROTOCOL_VERSION,
            "server_kind": "aiwa-oss-companion",
            "auth_mode": "bearer",
            "modules": modules,
            "plugins": plugins,
            "ota": {"supported": False, "channel": "none"},
        }

    def _read_open_tasks(self) -> list[dict[str, Any]]:
        decisions: list[dict[str, Any]] = []
        # 1. Read Core 5-column Markdown tables from 10 Projects/<slug>/TASKS.md
        projects_dir = self.workspace_root / "10 Projects"
        if _safe_is_dir(projects_dir):
            for proj in sorted(projects_dir.iterdir()):
                if not _safe_is_dir(proj):
                    continue
                tpath = proj / "TASKS.md"
                if not _safe_is_file(tpath):
                    continue
                for idx, line in enumerate(tpath.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                    s = line.strip()
                    if not (s.startswith("|") and s.endswith("|")):
                        continue
                    cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
                    if len(cells) < 4 or all(set(c) <= {"-", ":", " "} for c in cells):
                        continue
                    if cells[0].lower() in ("task", "id", "#"):
                        continue
                    title, owner, status = cells[0], cells[1], cells[3].lower()
                    if title.lower() == "example" and owner.lower() in ("owner", "name"):
                        continue
                    if status in ("done", "completed", "closed") or contains_secret(title):
                        continue
                    decisions.append(
                        {
                            "id": f"task-{proj.name}-{idx}",
                            "source": "task",
                            "level": "C",
                            "project": proj.name,
                            "confidential": False,
                            "title": title[:180],
                            "status": status or "open",
                            "actions": [
                                {"id": "done", "label": "DONE", "style": "ok"},
                                {"id": "defer", "label": "DEFER", "style": "muted"},
                            ],
                        }
                    )
        # 2. Also support root checkbox TASKS.md fallback
        tasks_path = self.workspace_root / "TASKS.md"
        if _safe_is_file(tasks_path):
            for idx, line in enumerate(tasks_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                m = TASK_LINE_RE.match(line)
                if not m:
                    continue
                title = m.group(1).strip()
                if not title or contains_secret(title):
                    continue
                decisions.append(
                    {
                        "id": f"task-{idx}",
                        "source": "task",
                        "level": "C",
                        "project": self.workspace_root.name,
                        "confidential": False,
                        "title": title[:180],
                        "status": "open",
                        "actions": [
                            {"id": "done", "label": "DONE", "style": "ok"},
                            {"id": "defer", "label": "DEFER", "style": "muted"},
                        ],
                    }
                )
        return decisions[:50]

    def _read_recent_inbox(self) -> list[dict[str, Any]]:
        if not _safe_is_dir(self.inbox_dir):
            return []
        files = [p for p in self.inbox_dir.iterdir() if _safe_is_file(p) and p.suffix.lower() == ".md"]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        out: list[dict[str, Any]] = []
        for p in files[:20]:
            out.append(
                {
                    "capture_id": p.stem,
                    "client_id": p.stem,
                    "kind": "note",
                    "project": self.workspace_root.name,
                    "title": p.stem[:120],
                    "confidential": False,
                    "status": "saved",
                    "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        return out

    def get_bootstrap(self) -> tuple[int, dict[str, Any]]:
        decisions = self._read_open_tasks()
        inbox_recent = self._read_recent_inbox()
        return 200, {
            "ok": True,
            "schema": "aiwa.mobile.bootstrap.v1",
            "generated_at": _utc_now(),
            "pulse": {
                "hosts_online": 1,
                "hosts_total": 1,
                "hosts": [
                    {
                        "id": "self-hosted",
                        "label": "AIWA Companion",
                        "online": True,
                        "status": "ok",
                        "detail": self.workspace_root.name,
                    }
                ],
                "workers_running": 0,
                "workers_total": 0,
                "workers": [],
                "pending_approvals": 0,
                "open_owner_tasks": len(decisions),
                "quotas": {},
            },
            "decisions": decisions,
            "voice": {
                "live_available": False,
                "live_enabled": False,
                "billing_mode": "oss-self-hosted",
                "payg_blocked": True,
                "daily_minutes_cap": 0,
                "daily_minutes_remaining": 0,
                "max_session_minutes": 0,
                "model": "none",
                "dictation_available": True,
                "max_audio_bytes": MAX_CAPTURE_BYTES,
            },
            "inbox_recent": inbox_recent,
        }

    def post_capture(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        client_id = re.sub(r"[^A-Za-z0-9._-]", "", str(payload.get("client_id") or "").strip())[:64]
        if not client_id:
            return 400, {"ok": False, "error": "missing_client_id"}
        title = str(payload.get("title") or "").strip()[:160]
        text = str(payload.get("text") or "").strip()[:32768]
        url = str(payload.get("url") or "").strip()[:2048]
        kind = str(payload.get("kind") or "note").strip()[:32]
        if not (title or text or url):
            return 400, {"ok": False, "error": "empty_capture"}
        if contains_secret(f"{title}\n{text}\n{url}"):
            return 400, {"ok": False, "error": "secret_detected"}

        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        fname = f"mobile-{client_id}.md"
        target = self.inbox_dir / fname
        if target.is_symlink():
            return 400, {"ok": False, "error": "unsafe_target"}
        if target.is_file():
            return 200, {"ok": True, "capture_id": target.stem, "duplicate": True}

        lines = [
            "---",
            f"client_id: {client_id}",
            f"kind: {kind}",
            f"captured_at: {_utc_now()}",
            "---",
            f"# {title or 'Mobile Capture'}",
            "",
        ]
        if url:
            lines.append(f"URL: {url}")
            lines.append("")
        if text:
            lines.append(text)
            lines.append("")
        target.write_text("\n".join(lines), encoding="utf-8")
        return 200, {"ok": True, "capture_id": target.stem, "duplicate": False}

    def post_decision(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        item_id = str(payload.get("id") or "").strip()
        decision = str(payload.get("decision") or "").strip().lower()
        if not item_id or decision not in {"done", "defer", "allow", "deny", "check"}:
            return 400, {"ok": False, "error": "invalid_decision"}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        audit = self.state_dir / "decisions.jsonl"
        if audit.is_symlink():
            return 400, {"ok": False, "error": "unsafe_audit_path"}
        rec = {"ts": _utc_now(), "id": item_id, "decision": decision}
        with open(audit, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return 200, {"ok": True, "recorded": rec}

    def get_wiki_snapshot(self) -> tuple[int, dict[str, Any]]:
        if self.wiki_dir is None or not _safe_is_dir(self.wiki_dir):
            return 404, {"ok": False, "error": "wiki_not_configured"}
        pages: list[dict[str, Any]] = []
        hasher = hashlib.sha256()
        for path in sorted(self.wiki_dir.rglob("*.md")):
            if len(pages) >= MAX_WIKI_PAGES:
                break
            if path.is_symlink() or not path.is_file():
                continue
            rel_parts = path.relative_to(self.wiki_dir).parts
            rel = path.relative_to(self.wiki_dir).as_posix()
            if any(part.startswith(".") for part in rel_parts):
                continue
            # Fail-closed privacy guard: never export raw/ dumps or cross-tier generated index files
            if rel_parts and (rel_parts[0] == "raw" or path.name.lower() == "index.md" or "index" in rel_parts[:-1]):
                continue
            try:
                raw = path.read_bytes()[:MAX_PAGE_BYTES].decode("utf-8", errors="replace")
            except OSError:
                continue
            # Fail-closed FULL frontmatter TOP-LEVEL sensitivity parsing (ignore indented nested metadata; duplicate -> fail-closed!)
            fm_match = re.match(r"\A---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|\Z)", raw)
            if not fm_match:
                continue
            sens_values: list[str] = []
            for fm_line in fm_match.group(1).splitlines():
                if not fm_line or fm_line[0] in (" ", "\t"):
                    continue
                sm = re.match(r"^sensitivity\s*:\s*(.*?)\s*$", fm_line, flags=re.IGNORECASE)
                if sm:
                    sens_values.append(sm.group(1).strip().strip("\"'").lower())
            if len(sens_values) != 1 or sens_values[0] not in ("public", "personal"):
                continue
            # Strip access blocks AND generated Backlinks sections (which could reference restricted titles)
            clean = strip_wiki_access_fields(raw)
            clean = re.sub(r"(?ms)^##\s+Backlinks\b.*$", "", clean).rstrip() + "\n"
            title = path.stem
            for ln in clean.splitlines():
                if ln.startswith("# "):
                    title = ln[2:].strip()[:140]
                    break
            page_sha = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]
            hasher.update(f"{rel}:{page_sha}\n".encode("utf-8"))
            pages.append(
                {
                    "path": rel,
                    "title": title,
                    "sha256": page_sha,
                    "body": clean,
                }
            )
        return 200, {
            "ok": True,
            "schema": "aiwa.mobile.wiki_snapshot.v1",
            "generated_at": _utc_now(),
            "etag": hasher.hexdigest()[:24],
            "page_count": len(pages),
            "pages": pages,
        }


def make_handler(backend: WorkspaceMobileBackend) -> type[BaseHTTPRequestHandler]:
    class MobileHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.end_headers()
            self.wfile.write(raw)

        def _require_auth(self) -> bool:
            hdrs = {k: v for k, v in self.headers.items()}
            if not backend.is_authorized(hdrs):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            p = parsed.path
            if p == "/healthz":
                self._send_json(200, {"ok": True, "service": "aiwa-mobile-companion", "protocol_version": PROTOCOL_VERSION})
                return
            if not self._require_auth():
                return
            if p in ("/api/mobile/v1/capabilities", "/api/mobile/capabilities"):
                code, res = backend.get_capabilities()
                self._send_json(code, res)
                return
            if p in ("/api/mobile/v1/bootstrap", "/api/mobile/bootstrap"):
                code, res = backend.get_bootstrap()
                self._send_json(code, res)
                return
            if p in ("/api/mobile/v1/wiki/snapshot", "/api/mobile/wiki/snapshot"):
                code, res = backend.get_wiki_snapshot()
                self._send_json(code, res)
                return
            if p in ("/api/mobile/v1/plugins", "/api/mobile/plugins"):
                self._send_json(200, {"ok": True, "plugins": backend.list_plugins()})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._require_auth():
                return
            parsed = urllib.parse.urlsplit(self.path)
            p = parsed.path
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return
            if length <= 0 or length > MAX_CAPTURE_BYTES:
                self._send_json(413, {"ok": False, "error": "payload_too_large"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"ok": False, "error": "json_object_required"})
                return
            if p in ("/api/mobile/v1/capture", "/api/mobile/capture"):
                code, res = backend.post_capture(body)
                self._send_json(code, res)
                return
            if p in ("/api/mobile/v1/decision", "/api/mobile/decision"):
                code, res = backend.post_decision(body)
                self._send_json(code, res)
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

    return MobileHandler


def run_demo() -> int:
    """Reproducible offline demo rehearsal on a synthetic temporary workspace."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "demo-ws"
        wiki = root / "wiki"
        wiki.mkdir(parents=True)
        (root / "TASKS.md").write_text("- [ ] Review weekly AI subscriptions\n- [ ] Publish v1.3 release notes\n", encoding="utf-8")
        (wiki / "welcome.md").write_text("---\nsensitivity: personal\n---\n# Demo Wiki\n\naccess: should-be-stripped\n\nOffline note body.\n", encoding="utf-8")
        tok = ensure_token_file(Path(td) / "mobile-token")
        be = WorkspaceMobileBackend(root, token=tok, wiki_dir=wiki)
        _, caps = be.get_capabilities()
        _, boot = be.get_bootstrap()
        _, snap = be.get_wiki_snapshot()
        _, cap = be.post_capture({"client_id": "demo-1", "title": "Quick idea", "text": "Test offline sync"})
        print(
            json.dumps(
                {
                    "ok": True,
                    "demo": True,
                    "capabilities_modules": caps["modules"],
                    "open_tasks": len(boot["decisions"]),
                    "wiki_pages": snap["page_count"],
                    "access_stripped": "should-be-stripped" not in snap["pages"][0]["body"],
                    "capture_saved": cap["ok"],
                },
                indent=2,
            )
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mobile_server.py", description="AIWA Mobile Companion (Protocol v1)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pair = sub.add_parser("pair", help="Generate 0600 bearer token and print aiwa://pair URI")
    p_pair.add_argument("--url", required=True, help="Public https:// URL where your server is reachable")
    p_pair.add_argument("--token-file", default=str(Path.home() / ".config" / "aiwa" / "mobile-token"))

    p_serve = sub.add_parser("serve", help="Run localhost AIWA Mobile Protocol v1 HTTP server")
    p_serve.add_argument("--workspace", required=True, help="Path to AIWA workspace root")
    p_serve.add_argument("--wiki-dir", default="", help="Optional path to Markdown wiki directory")
    p_serve.add_argument("--plugins-dir", default="", help="Optional path to static HTML5 plugins directory")
    p_serve.add_argument("--token-file", default=str(Path.home() / ".config" / "aiwa" / "mobile-token"))
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8788)

    sub.add_parser("demo", help="Run offline synthetic rehearsal without opening a network socket")

    args = parser.parse_args(argv)
    if args.cmd == "demo":
        return run_demo()
    if args.cmd == "pair":
        tok = ensure_token_file(Path(args.token_file).expanduser())
        print(build_pairing_uri(args.url, tok))
        return 0
    if args.cmd == "serve":
        tok = ensure_token_file(Path(args.token_file).expanduser())
        be = WorkspaceMobileBackend(
            Path(args.workspace).expanduser(),
            token=tok,
            wiki_dir=Path(args.wiki_dir).expanduser() if args.wiki_dir else None,
            plugins_dir=Path(args.plugins_dir).expanduser() if args.plugins_dir else None,
        )
        srv = ThreadingHTTPServer((args.host, int(args.port)), make_handler(be))
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
