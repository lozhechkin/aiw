#!/usr/bin/env python3
"""AIWA Provider-Agnostic Session Hub (Public Standalone Module, AD-19 Clean).

Decouples personal AI chats from any single provider/IDE by storing vendor-neutral
threads and per-backend session bindings in a local `0600` SQLite WAL database while
routing turns across local CLIs, remote SSH nodes, loopback LLM gateways, or Ollama:
  - claude      (Claude Code CLI with `--resume`)
  - codex       (OpenAI Codex CLI, read-only sandbox)
  - opencode    (OpenCode CLI)
  - gemini-acp  (Gemini CLI / ACP adapter)
  - omp         (Pi / oh-my-pi CLI)
  - gateway     (OpenAI-compatible loopback LLM Gateway)
  - local       ($0 local Ollama)

Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

SESSION_BACKENDS: tuple[str, ...] = (
    "claude",
    "codex",
    "opencode",
    "gemini-acp",
    "omp",
    "gateway",
    "local",
)

BACKEND_ALIASES: dict[str, str] = {
    "claude": "claude",
    "claude-code": "claude",
    "codex": "codex",
    "opencode": "opencode",
    "gemini-acp": "gemini-acp",
    "gemini": "gemini-acp",
    "omp": "omp",
    "pi": "omp",
    "gateway": "gateway",
    "gw": "gateway",
    "llm-gateway": "gateway",
    "local": "local",
    "ollama": "local",
}

_SAFE_THREAD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,48}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,48}$")
_SAFE_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?:AGE-SECRET-KEY-1[A-Z0-9]{10,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,})\b)",
    re.IGNORECASE,
)
_UMASK_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sh_threads (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT 'general',
    active_backend TEXT NOT NULL DEFAULT 'local',
    external_session_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sh_bindings (
    thread_id TEXT NOT NULL,
    backend TEXT NOT NULL,
    external_session_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, backend)
);
CREATE TABLE IF NOT EXISTS sh_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    role TEXT NOT NULL,
    backend TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sh_msg_thread ON sh_messages(thread_id, created_at);
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirects_disabled", headers, fp)


_SAFE_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_secret(text: str) -> bool:
    return bool(text and _SECRET_RE.search(text))


def normalize_backend_name(raw: str) -> str:
    return BACKEND_ALIASES.get(str(raw or "").strip().lower(), "")


def validate_loopback_gateway_url(raw_url: str) -> str:
    candidate = str(raw_url or "http://127.0.0.1:7684").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(candidate)
    try:
        port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme != "http"
        or parsed.hostname not in ("127.0.0.1", "localhost")
        or not port
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        return ""
    return f"http://{parsed.hostname}:{port}"


def parse_remote_backend_hosts(raw: str | None = None) -> dict[str, str]:
    spec = os.environ.get("AIWA_REMOTE_BACKEND_HOSTS", "") if raw is None else raw
    out: dict[str, str] = {}
    for part in str(spec or "").split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        b = normalize_backend_name(k)
        h = v.strip()
        if b in ("claude", "codex", "opencode", "gemini-acp", "omp") and _SAFE_SSH_HOST_RE.fullmatch(h):
            out[b] = h
    return out


def probe_backends(*, gateway_url: str = "", remote_hosts: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    remotes = parse_remote_backend_hosts() if remote_hosts is None else remote_hosts
    has_ssh = bool(shutil.which("ssh"))

    def _cli(name: str, binary: str, transport: str) -> dict[str, Any]:
        if shutil.which(binary):
            return {"id": name, "available": True, "transport": transport}
        rhost = remotes.get(name, "")
        if rhost and has_ssh and _SAFE_SSH_HOST_RE.fullmatch(rhost):
            return {"id": name, "available": True, "transport": f"ssh:{rhost}"}
        return {"id": name, "available": False, "transport": transport}

    gw_url = validate_loopback_gateway_url(gateway_url)
    gw_ok = False
    if gw_url:
        try:
            with _SAFE_OPENER.open(urllib.request.Request(f"{gw_url}/healthz"), timeout=1.5) as resp:
                gw_ok = int(getattr(resp, "status", 0)) == 200
        except (OSError, urllib.error.URLError, ValueError):
            gw_ok = False

    return {
        "claude": _cli("claude", "claude", "cli"),
        "codex": _cli("codex", "codex", "cli"),
        "opencode": _cli("opencode", "opencode", "cli"),
        "gemini-acp": _cli("gemini-acp", "gemini", "cli/acp"),
        "omp": _cli("omp", "omp", "cli"),
        "gateway": {"id": "gateway", "available": gw_ok, "transport": "http-loopback"},
        "local": {"id": "local", "available": bool(shutil.which("ollama")), "transport": "local-ollama"},
    }


def _extract_reply(raw_stdout: str) -> tuple[str, str]:
    txt = (raw_stdout or "").strip()
    if not txt:
        return "", ""
    for cand in ([ln.strip() for ln in reversed(txt.splitlines()) if ln.strip().startswith("{")] + [txt]):
        if not cand.startswith("{"):
            continue
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict):
            sid = str(obj.get("session_id") or obj.get("sessionId") or obj.get("conversation_id") or "").strip()
            for key in ("result", "response", "text", "output", "message"):
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip(), sid
    return txt, ""


def exec_backend_turn(
    backend: str,
    external_id: str,
    prompt: str,
    *,
    gateway_url: str = "",
    gateway_model: str = "aiwa-auto",
    timeout: int = 120,
) -> dict[str, Any]:
    if has_secret(prompt):
        return {"ok": False, "error": "secret_rejected", "offline": False}
    prov = normalize_backend_name(backend)
    if not prov:
        return {"ok": False, "error": f"unsupported_backend:{backend}", "offline": True}

    if prov == "gateway":
        url = validate_loopback_gateway_url(gateway_url)
        if not url:
            return {"ok": False, "error": "invalid_gateway_url", "offline": True}
        payload = json.dumps(
            {"model": gateway_model, "messages": [{"role": "user", "content": prompt}], "stream": False}
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        tok = os.environ.get("AIWA_GW_TOKEN", "").strip()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(f"{url}/v1/chat/completions", data=payload, headers=headers, method="POST")
        try:
            with _SAFE_OPENER.open(req, timeout=min(90, int(timeout))) as resp:
                data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
            content = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if content:
                return {"ok": True, "text": content[:4000], "backend": "gateway"}
            return {"ok": False, "error": "gateway_empty_reply", "offline": True}
        except (OSError, urllib.error.URLError, ValueError) as exc:
            return {"ok": False, "error": f"gateway_error:{type(exc).__name__}", "offline": True}

    if prov == "local":
        exe = shutil.which("ollama")
        if not exe:
            return {"ok": False, "error": "ollama_cli_missing", "offline": True}
        model = os.environ.get("AIWA_LOCAL_MODEL", "qwen3:14b").strip() or "qwen3:14b"
        proc = subprocess.run([exe, "run", model], input=prompt, capture_output=True, text=True, timeout=timeout, check=False)
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out:
            return {"ok": True, "text": out[:4000], "backend": "local"}
        return {"ok": False, "error": f"ollama_rc_{proc.returncode}", "offline": True}

    remotes = parse_remote_backend_hosts()
    safe_prompt = (" " + prompt) if prompt.startswith("-") else prompt
    binary_map = {"claude": "claude", "codex": "codex", "opencode": "opencode", "gemini-acp": "gemini", "omp": "omp"}
    exe = shutil.which(binary_map[prov])
    rhost = remotes.get(prov, "")
    if not exe and not rhost:
        return {"ok": False, "error": f"{prov}_cli_missing", "offline": True}

    if exe:
        if prov == "claude":
            cmd = [exe, "-p", "--output-format", "json", "--permission-mode", "plan"]
            if _UUID_RE.fullmatch(external_id or ""):
                cmd.extend(["--resume", external_id])
            cmd.append(safe_prompt)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        elif prov == "codex":
            with tempfile.TemporaryDirectory(prefix="aiwa-codex-") as td:
                out_f = Path(td) / "last.txt"
                cmd = [exe, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--output-last-message", str(out_f), "-"]
                proc = subprocess.run(cmd, cwd=td, input=prompt, capture_output=True, text=True, timeout=timeout, check=False)
                if proc.returncode == 0 and out_f.is_file():
                    body = out_f.read_text(encoding="utf-8", errors="replace").strip()
                    if body:
                        return {"ok": True, "text": body[:4000], "backend": "codex"}
        elif prov == "opencode":
            proc = subprocess.run([exe, "run", "--format", "json", safe_prompt], capture_output=True, text=True, timeout=timeout, check=False)
        elif prov == "gemini-acp":
            proc = subprocess.run([exe, "-p", safe_prompt, "--output-format", "json"], capture_output=True, text=True, timeout=timeout, check=False)
        else:
            proc = subprocess.run([exe, "--print", safe_prompt], capture_output=True, text=True, timeout=timeout, check=False)
    else:
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            return {"ok": False, "error": "ssh_missing", "offline": True}
        remote_cmd_map = {
            "claude": "claude -p --output-format json --permission-mode plan",
            "codex": "codex exec --ephemeral --skip-git-repo-check --sandbox read-only -",
            "opencode": "opencode run --format json",
            "gemini-acp": "gemini --output-format json",
            "omp": "omp --print",
        }
        cmd = [ssh_bin, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", rhost, remote_cmd_map[prov]]
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, check=False)

    reply, sid = _extract_reply(proc.stdout or "")
    if proc.returncode == 0 and reply:
        res: dict[str, Any] = {"ok": True, "text": reply[:4000], "backend": prov}
        if sid:
            res["conversation_id"] = sid
        return res
    return {"ok": False, "error": f"{prov}_rc_{proc.returncode}", "offline": True}


class SessionHubStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        if self.db_path.is_symlink() or self.db_path.parent.is_symlink():
            raise OSError("Refusing symlink for session-hub.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with _UMASK_LOCK:
            old_umask = os.umask(0o077)
            try:
                with self.connect() as conn:
                    conn.executescript(_SCHEMA)
            finally:
                os.umask(old_umask)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def create_thread(self, *, title: str, project: str = "general", backend: str = "local", external_session_id: str = "") -> dict[str, Any]:
        if has_secret(title):
            raise ValueError("secret_rejected")
        canon = normalize_backend_name(backend)
        if not canon:
            raise ValueError(f"unsupported_backend:{backend}")
        proj = project.strip().lower() if _SAFE_SLUG_RE.fullmatch(project.strip().lower()) else "general"
        tid = f"sh-{int(time.time())}-{secrets.token_hex(3)}"
        ext = external_session_id.strip() or f"sh-{canon}-{tid[-6:]}"
        now = utc_now()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO sh_threads (id, title, project, active_backend, external_session_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid, title.strip()[:120] or "New Chat", proj, canon, ext, now, now),
            )
            conn.execute("INSERT INTO sh_bindings (thread_id, backend, external_session_id, updated_at) VALUES (?, ?, ?, ?)", (tid, canon, ext, now))
            conn.execute("COMMIT")
        return self.get_thread(tid) or {}

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        if not _SAFE_THREAD_ID_RE.fullmatch(str(thread_id or "").strip().lower()):
            return None
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM sh_threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            b_rows = conn.execute("SELECT backend, external_session_id FROM sh_bindings WHERE thread_id = ?", (thread_id,)).fetchall()
            d["bindings"] = {str(r["backend"]): str(r["external_session_id"]) for r in b_rows}
            msgs = conn.execute("SELECT * FROM sh_messages WHERE thread_id = ? ORDER BY created_at ASC", (thread_id,)).fetchall()
            d["messages"] = [dict(m) for m in msgs]
            return d

    def list_threads(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM sh_threads ORDER BY updated_at DESC LIMIT 100").fetchall()
            return [dict(r) for r in rows]

    def switch_backend(self, thread_id: str, target_backend: str, *, external_session_id: str = "") -> dict[str, Any]:
        canon = normalize_backend_name(target_backend)
        if not canon:
            raise ValueError(f"unsupported_backend:{target_backend}")
        now = utc_now()
        restored = False
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM sh_threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                raise KeyError(f"thread_not_found:{thread_id}")
            if row["active_backend"] and row["external_session_id"]:
                conn.execute(
                    "INSERT INTO sh_bindings (thread_id, backend, external_session_id, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(thread_id, backend) DO UPDATE SET external_session_id=excluded.external_session_id, updated_at=excluded.updated_at",
                    (thread_id, row["active_backend"], row["external_session_id"], now),
                )
            if external_session_id.strip():
                next_ext = external_session_id.strip()
            else:
                b = conn.execute("SELECT external_session_id FROM sh_bindings WHERE thread_id = ? AND backend = ?", (thread_id, canon)).fetchone()
                if b and b["external_session_id"]:
                    next_ext = str(b["external_session_id"])
                    restored = True
                else:
                    next_ext = f"sh-{canon}-{thread_id[-6:]}"
            conn.execute(
                "INSERT INTO sh_bindings (thread_id, backend, external_session_id, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(thread_id, backend) DO UPDATE SET external_session_id=excluded.external_session_id, updated_at=excluded.updated_at",
                (thread_id, canon, next_ext, now),
            )
            conn.execute("UPDATE sh_threads SET active_backend=?, external_session_id=?, updated_at=? WHERE id=?", (canon, next_ext, now, thread_id))
            conn.execute("COMMIT")
        th = self.get_thread(thread_id) or {}
        th["restored"] = restored
        return th

    def send_turn(self, thread_id: str, prompt: str, *, exec_fn: Callable[[str, str, str], dict[str, Any]] | None = None) -> dict[str, Any]:
        if has_secret(prompt):
            return {"ok": False, "error": "secret_rejected"}
        th = self.get_thread(thread_id)
        if not th:
            return {"ok": False, "error": "thread_not_found"}
        now = utc_now()
        backend = th["active_backend"]
        ext = th["external_session_id"]
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO sh_messages (id, thread_id, role, backend, content, status, created_at) VALUES (?, ?, 'user', ?, ?, 'ok', ?)",
                (f"m-{secrets.token_hex(4)}", thread_id, backend, prompt, now),
            )
            conn.execute("COMMIT")
        runner = exec_fn or (lambda b, e, p: exec_backend_turn(b, e, p))
        res = runner(backend, ext, prompt)
        reply = str(res.get("text") or res.get("error") or "backend_failed")
        if has_secret(reply):
            reply = "[REDACTED: secret pattern detected in output]"
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO sh_messages (id, thread_id, role, backend, content, status, created_at) VALUES (?, ?, 'assistant', ?, ?, ?, ?)",
                (f"m-{secrets.token_hex(4)}", thread_id, backend, reply, "ok" if res.get("ok") else "error", utc_now()),
            )
            conn.execute("UPDATE sh_threads SET updated_at=? WHERE id=?", (utc_now(), thread_id))
            conn.execute("COMMIT")
        return {"ok": bool(res.get("ok")), "backend": backend, "reply": reply}

    def export_markdown(self, thread_id: str) -> str:
        th = self.get_thread(thread_id)
        if not th:
            raise KeyError(f"thread_not_found:{thread_id}")
        lines = [f"# {th['title']}", "", f"- Project: `{th['project']}`", f"- Active backend: `{th['active_backend']}`", ""]
        for m in th["messages"]:
            who = "User" if m["role"] == "user" else m["backend"]
            lines.extend([f"## {who} ({m['created_at']})", "", m["content"], ""])
        return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AIWA Provider-Agnostic Session Hub")
    ap.add_argument("--db", default=str(Path.home() / ".local" / "state" / "aiwa" / "session-hub.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backends")
    sub.add_parser("threads")
    p_new = sub.add_parser("create")
    p_new.add_argument("--title", required=True)
    p_new.add_argument("--project", default="general")
    p_new.add_argument("--backend", default="local")
    p_sw = sub.add_parser("switch")
    p_sw.add_argument("thread_id")
    p_sw.add_argument("backend")
    p_send = sub.add_parser("send")
    p_send.add_argument("thread_id")
    p_send.add_argument("prompt")
    p_exp = sub.add_parser("export-md")
    p_exp.add_argument("thread_id")

    args = ap.parse_args(argv)
    if args.cmd == "backends":
        print(json.dumps({"ok": True, "backends": probe_backends()}, indent=2))
        return 0
    store = SessionHubStore(Path(args.db))
    if args.cmd == "threads":
        print(json.dumps({"ok": True, "threads": store.list_threads()}, indent=2))
        return 0
    if args.cmd == "create":
        print(json.dumps({"ok": True, "thread": store.create_thread(title=args.title, project=args.project, backend=args.backend)}, indent=2))
        return 0
    if args.cmd == "switch":
        print(json.dumps({"ok": True, "thread": store.switch_backend(args.thread_id, args.backend)}, indent=2))
        return 0
    if args.cmd == "send":
        res = store.send_turn(args.thread_id, args.prompt)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "export-md":
        print(store.export_markdown(args.thread_id))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
