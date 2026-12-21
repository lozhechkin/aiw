"""Shared security helpers, secret redaction patterns, and file-safety guards."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat

MAX_SCAN_BYTES = 2 * 1024 * 1024

SECRET_FILENAME_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx")
ENV_TEMPLATE_NAMES = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})
CLOUD_SYNC_MARKERS = (
    "googledrive",
    "google drive",
    "cloudstorage",
    "icloud",
    "mobile documents",
    "dropbox",
    "onedrive",
)

# High-confidence inline secret patterns (never printed; used only for redaction/detection)
PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
TOKEN_PATTERNS = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{25,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b"),
)
ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")
SENSITIVE_KEY_HINTS = ("SECRET", "TOKEN", "API_KEY", "APIKEY", "PASSWORD", "PASSWD", "PRIVATE_KEY", "CREDENTIAL")


def is_symlink(path: Path) -> bool:
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except OSError:
        return False


def check_regular_non_symlink(path: Path, max_bytes: int = MAX_SCAN_BYTES) -> None:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"refusing symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular file: {path}")
    if st.st_size > max_bytes:
        raise ValueError(f"file exceeds {max_bytes} bytes: {path}")


def is_secret_filename(path: Path) -> bool:
    name = path.name.lower()
    if name in ENV_TEMPLATE_NAMES or name.endswith(".example") or name.endswith(".sample"):
        return False
    if name == ".env" or name.startswith(".env.") or name.endswith(".env"):
        return True
    if name.endswith(SECRET_FILENAME_SUFFIXES):
        return True
    if "age" in name and name.endswith(".txt") and ("key" in name or "identity" in name):
        return True
    if name in ("credentials.json", "service-account.json", "secrets.yaml", "secrets.yml", "secrets.json"):
        return True
    return False


def parse_env_assignments(text: str) -> list[tuple[str, str]]:
    """Parse KEY=VALUE assignments from a .env file without shell evaluation."""
    pairs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = ENV_LINE_RE.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].strip()
        pairs.append((key, val))
    return pairs


def fingerprint_secret(value: str) -> str:
    """Return a non-reversible truncated SHA-256 fingerprint for duplicate detection only."""
    return "fp:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def redact_inline_secrets(text: str) -> tuple[str, int]:
    """Redact private key blocks and high-confidence inline tokens."""
    count = 0
    out, n_pk = PRIVATE_KEY_BLOCK_RE.subn("[REDACTED_PRIVATE_KEY]", text)
    count += n_pk
    for pat in TOKEN_PATTERNS:
        out, n_tok = pat.subn("[REDACTED_SECRET]", out)
        count += n_tok
    return out, count


def detect_git_or_sync_ancestor(path: Path) -> str | None:
    """Return reason if path lies inside a Git repo or cloud-synced directory."""
    resolved = path.expanduser().resolve()
    parts_lower = [p.lower() for p in resolved.parts]
    for marker in CLOUD_SYNC_MARKERS:
        if any(marker in part for part in parts_lower):
            return f"cloud_sync_folder:{marker}"
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            return f"git_repository:{parent}"
    return None


def atomic_write_0600(target: Path, content: bytes) -> None:
    """Atomically write bytes with 0600 permissions and O_NOFOLLOW protection."""
    target = target.expanduser()
    if target.exists() or target.is_symlink():
        if is_symlink(target):
            raise ValueError(f"refusing symlink output target: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}"
    if tmp.exists() or tmp.is_symlink():
        os.unlink(tmp)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        os.write(fd, content)
    finally:
        os.close(fd)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    if os.name != "nt":
        os.chmod(target, 0o600)
