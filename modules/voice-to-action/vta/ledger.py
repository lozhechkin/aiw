"""Immutable 0600 append-only transcript ledger with secret redaction & local STT hook."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from typing import Any


PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("provider_api_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{20,}\b")),
    (
        "inline_credential",
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|secret[_-]?key|password|passwd)\s*[:=]\s*['\"]?([A-Za-z0-9._\-/+=]{12,})['\"]?"
        ),
    ),
]


def redact_secrets(text: str) -> tuple[str, list[str]]:
    """Scrub secret-like material before writing any transcript bytes to disk."""
    found: list[str] = []
    out = text

    if PRIVATE_KEY_RE.search(out):
        out = PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", out)
        found.append("private_key")

    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(out):
            if kind == "inline_credential":
                out = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED_SECRET]", out)
            elif kind == "bearer_token":
                out = pattern.sub("Bearer [REDACTED_SECRET]", out)
            else:
                out = pattern.sub("[REDACTED_SECRET]", out)
            found.append(kind)

    return out, sorted(set(found))


def _ensure_secure_dir(directory: Path) -> None:
    if directory.is_symlink():
        raise ValueError(f"Refusing symlink ledger directory: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass


def _open_nofollow(path: Path, flags: int, mode: int = 0o600) -> int:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink path: {path}")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags | nofollow, mode)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return fd


def _append_secure_line(path: Path, line: str) -> None:
    fd = _open_nofollow(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (line + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def _write_secure_json(path: Path, payload: dict[str, Any]) -> None:
    fd = _open_nofollow(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def run_stt_hook(audio_path: Path, stt_cmd: str, timeout_sec: int = 120) -> str:
    """Invoke a user-configured local STT executable without shell=True."""
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    argv = shlex.split(stt_cmd)
    if not argv:
        raise ValueError("Empty --stt-cmd")

    replaced = False
    resolved_argv: list[str] = []
    for token in argv:
        if "{audio}" in token:
            resolved_argv.append(token.replace("{audio}", str(audio_path)))
            replaced = True
        else:
            resolved_argv.append(token)
    if not replaced:
        resolved_argv.append(str(audio_path))

    proc = subprocess.run(
        resolved_argv,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Local STT hook failed (rc={proc.returncode}): {err[:300]}")
    transcript = proc.stdout.strip()
    if not transcript:
        raise RuntimeError("Local STT hook returned an empty transcript")
    return transcript


def make_session_id(text: str, date_str: str) -> str:
    digest = hashlib.sha256(f"{date_str}:{text}".encode("utf-8")).hexdigest()[:8]
    return f"VTA-{date_str.replace('-', '')}-{digest}"


def ingest_transcript(
    ledger_dir: Path,
    raw_text: str,
    *,
    source: str = "text",
    session_id: str | None = None,
    recorded_at: str | None = None,
) -> dict[str, Any]:
    """Redact secrets and append an immutable transcript entry to the 0600 ledger."""
    _ensure_secure_dir(ledger_dir)
    now_iso = recorded_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    date_str = now_iso[:10]

    redacted_text, redactions = redact_secrets(raw_text.strip())
    if not redacted_text:
        raise ValueError("Transcript text is empty")

    sid = session_id or make_session_id(redacted_text, date_str)
    sha256 = hashlib.sha256(redacted_text.encode("utf-8")).hexdigest()

    entry: dict[str, Any] = {
        "schema": "aiwa-vta-transcript-v1",
        "session_id": sid,
        "recorded_at": now_iso,
        "source": source,
        "sha256": sha256,
        "redacted_secret_kinds": redactions,
        "char_count": len(redacted_text),
        "text": redacted_text,
    }

    transcript_path = ledger_dir / "raw-transcript.jsonl"
    session_path = ledger_dir / "session.json"

    _append_secure_line(transcript_path, json.dumps(entry, ensure_ascii=False))

    existing_count = 0
    if session_path.is_file() and not session_path.is_symlink():
        try:
            prev = json.loads(session_path.read_text(encoding="utf-8"))
            existing_count = int(prev.get("entry_count", 0))
        except (OSError, ValueError, TypeError):
            existing_count = 0

    session_meta: dict[str, Any] = {
        "schema": "aiwa-vta-session-v1",
        "session_id": sid,
        "updated_at": now_iso,
        "entry_count": existing_count + 1,
        "latest_sha256": sha256,
        "latest_source": source,
        "redacted_secret_kinds": redactions,
        "ledger_file": "raw-transcript.jsonl",
    }
    _write_secure_json(session_path, session_meta)
    return entry


def read_ledger(ledger_dir: Path) -> list[dict[str, Any]]:
    """Read and checksum-verify all entries in raw-transcript.jsonl."""
    transcript_path = ledger_dir / "raw-transcript.jsonl"
    if transcript_path.is_symlink():
        raise ValueError(f"Refusing symlink transcript file: {transcript_path}")
    if not transcript_path.is_file():
        raise FileNotFoundError(f"Transcript ledger not found: {transcript_path}")

    entries: list[dict[str, Any]] = []
    for idx, line in enumerate(transcript_path.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        item = json.loads(raw)
        expected = hashlib.sha256(str(item.get("text", "")).encode("utf-8")).hexdigest()
        item["integrity_ok"] = expected == item.get("sha256")
        item["line_number"] = idx
        entries.append(item)
    return entries
