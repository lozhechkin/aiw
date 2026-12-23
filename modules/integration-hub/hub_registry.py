"""Portable zero-secret integration registry loader, health prober, and AGENTS.md syncer.

Pure Python 3.9+ stdlib. Never stores or accepts credentials; refuses symlinks and
secret-like strings fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any, Callable, Sequence

VALID_MODES = frozenset({"read-only", "read-write"})
VALID_SENSITIVITY = frozenset({"public", "personal", "confidential"})
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$", re.ASCII)
MAX_REGISTRY_BYTES = 256 * 1024

BEGIN_MARKER = "<!-- BEGIN AIWA-INTEGRATIONS -->"
END_MARKER = "<!-- END AIWA-INTEGRATIONS -->"

SECRET_RE = re.compile(
    r"(?:"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    r"|\bsk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}\b"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bBearer\s+(?=[A-Za-z0-9._~+/=-]*(?:[0-9._~+/=-]|(?-i:[A-Z])))[A-Za-z0-9._~+/=-]{12,}\b"
    r"|(?<![A-Za-z0-9])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\s*[:=]\s*['\"]?[^\s'\"]{8,}"
    r")",
    re.IGNORECASE,
)
OTP_FWD_RE = re.compile(
    r"(?i)\b(?:verification|security|login|sign[- ]?in|one[- ]?time|2fa|mfa|otp|confirm(?:ation)?)"
    r"(?:\s+[a-z0-9_-]+){0,3}\s*(?:code|pin|passcode)?\s*(?:is|:|#|-)?\s*\b\d{4,8}\b"
)
OTP_REV_RE = re.compile(
    r"(?i)\b\d{4,8}\b(?:\s+is)?\s+(?:your\s+)?(?:verification|security|login|one[- ]?time|2fa|mfa|otp)\s*(?:code|pin)"
)
ANSI_CTL_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class IntegrationRegistryError(ValueError):
    """Raised when integrations YAML is missing, unsafe, or invalid."""


@dataclass(frozen=True)
class IntegrationSpec:
    id: str
    domain: str
    display_name: str
    mode: str
    sensitivity_max: str
    provider_runtime: str
    cli: str
    health_cmd: tuple[str, ...]
    triggers: tuple[str, ...]
    auto_include: bool
    notes: str


def has_secret(text: str) -> bool:
    return bool(SECRET_RE.search(str(text or "")))


def scrub_text(text: str, max_len: int = 4000) -> str:
    """Redact credentials, OTP codes, and terminal control characters."""
    s = ANSI_CTL_RE.sub("", str(text or ""))
    s = SECRET_RE.sub("[REDACTED]", s)
    s = OTP_FWD_RE.sub("[REDACTED_OTP]", s)
    s = OTP_REV_RE.sub("[REDACTED_OTP]", s)
    if max_len > 0 and len(s) > max_len:
        return s[:max_len].rstrip() + "..."
    return s


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _parse_inline_list(val: str) -> list[str]:
    s = val.strip()
    if not s:
        return []
    if s.startswith("["):
        if not s.endswith("]"):
            raise IntegrationRegistryError(f"unclosed inline list: {s!r}")
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_strip_quotes(part) for part in inner.split(",") if _strip_quotes(part)]
    if s.endswith("]"):
        raise IntegrationRegistryError(f"unmatched ']' in value: {s!r}")
    return [_strip_quotes(s)]


def _parse_bool(val: str, *, field_name: str = "boolean") -> bool:
    s = _strip_quotes(val).lower()
    if s in ("true", "yes", "1"):
        return True
    if s in ("false", "no", "0"):
        return False
    raise IntegrationRegistryError(f"invalid {field_name} value {val!r} (expected true/false)")


def _read_regular_text(path: Path, *, max_bytes: int = MAX_REGISTRY_BYTES) -> str:
    if path.is_symlink():
        raise IntegrationRegistryError(f"refusing to read symlinked file: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise IntegrationRegistryError(f"cannot open file: {exc.strerror or exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise IntegrationRegistryError(f"path must be a regular file: {path.name}")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > max_bytes:
        raise IntegrationRegistryError(f"file exceeds {max_bytes} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IntegrationRegistryError(f"file is not valid UTF-8: {path.name}") from exc


def load_registry(path: Path) -> tuple[list[IntegrationSpec], dict[str, dict[str, Any]]]:
    """Parse integrations YAML fail-closed with zero third-party dependencies."""
    text = _read_regular_text(path)
    if has_secret(text):
        raise IntegrationRegistryError("registry contains secret-like text (fail-closed)")

    section = ""
    saw_schema_version = False
    current_domain = ""
    domain_policies: dict[str, dict[str, Any]] = {}
    raw_items: list[dict[str, str]] = []
    cur_item: dict[str, str] | None = None

    for lineno, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            cur_item = None
            current_domain = ""
            if ":" not in stripped:
                raise IntegrationRegistryError(f"line {lineno}: invalid top-level entry")
            key, val = stripped.split(":", 1)
            key = key.strip()
            val = val.strip()
            if key == "schema_version":
                if val != "1":
                    raise IntegrationRegistryError(f"unsupported schema_version: {val!r}")
                saw_schema_version = True
                section = ""
            elif key in ("domain_policies", "integrations"):
                section = key
            else:
                raise IntegrationRegistryError(f"line {lineno}: unknown top-level key {key!r}")
            continue

        if section == "domain_policies":
            if indent == 2 and stripped.endswith(":"):
                current_domain = stripped[:-1].strip()
                if not SAFE_ID_RE.fullmatch(current_domain):
                    raise IntegrationRegistryError(f"line {lineno}: invalid domain policy key {current_domain!r}")
                domain_policies[current_domain] = {}
            elif indent >= 4 and current_domain and ":" in stripped:
                k, v = stripped.split(":", 1)
                k = k.strip()
                v = v.strip()
                if v.startswith("[") or v.endswith("]"):
                    domain_policies[current_domain][k] = _parse_inline_list(v)
                elif v.lower() in ("true", "false"):
                    domain_policies[current_domain][k] = _parse_bool(v, field_name=k)
                else:
                    domain_policies[current_domain][k] = _strip_quotes(v)
            else:
                raise IntegrationRegistryError(f"line {lineno}: malformed line in domain_policies")
        elif section == "integrations":
            if stripped.startswith("- "):
                cur_item = {}
                raw_items.append(cur_item)
                rest = stripped[2:].strip()
                if ":" not in rest:
                    raise IntegrationRegistryError(f"line {lineno}: malformed integration list item")
                k, v = rest.split(":", 1)
                cur_item[k.strip()] = v.strip()
            elif cur_item is not None and ":" in stripped:
                k, v = stripped.split(":", 1)
                cur_item[k.strip()] = v.strip()
            else:
                raise IntegrationRegistryError(f"line {lineno}: malformed line in integrations")
        else:
            raise IntegrationRegistryError(f"line {lineno}: unexpected indented line outside section")

    if not saw_schema_version:
        raise IntegrationRegistryError("missing required schema_version: 1")

    specs: list[IntegrationSpec] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items, 1):
        iid = _strip_quotes(item.get("id", ""))
        domain = _strip_quotes(item.get("domain", ""))
        mode = _strip_quotes(item.get("mode", ""))
        sens = _strip_quotes(item.get("sensitivity_max", ""))
        cli = _strip_quotes(item.get("cli", ""))
        if not SAFE_ID_RE.fullmatch(iid):
            raise IntegrationRegistryError(f"integration #{idx}: invalid id {iid!r}")
        if iid in seen_ids:
            raise IntegrationRegistryError(f"duplicate integration id: {iid!r}")
        seen_ids.add(iid)
        if not SAFE_ID_RE.fullmatch(domain):
            raise IntegrationRegistryError(f"integration {iid!r}: invalid domain {domain!r}")
        if mode not in VALID_MODES:
            raise IntegrationRegistryError(f"integration {iid!r}: invalid mode {mode!r}")
        if sens not in VALID_SENSITIVITY:
            raise IntegrationRegistryError(f"integration {iid!r}: invalid sensitivity_max {sens!r}")
        if not cli or cli in (".", "..") or any(c.isspace() for c in cli) or "/" in cli or "\\" in cli:
            raise IntegrationRegistryError(f"integration {iid!r}: invalid cli {cli!r}")
        specs.append(
            IntegrationSpec(
                id=iid,
                domain=domain,
                display_name=_strip_quotes(item.get("display_name", iid)),
                mode=mode,
                sensitivity_max=sens,
                provider_runtime=_strip_quotes(item.get("provider_runtime", "local-cli")),
                cli=cli,
                health_cmd=tuple(_parse_inline_list(item.get("health_cmd", ""))),
                triggers=tuple(_parse_inline_list(item.get("triggers", ""))),
                auto_include=_parse_bool(item.get("auto_include", "false"), field_name="auto_include"),
                notes=_strip_quotes(item.get("notes", "")),
            )
        )
    if not specs:
        raise IntegrationRegistryError("registry defines no integrations")
    return specs, domain_policies


def resolve_cli_binary(cli_name: str) -> str | None:
    """Resolve CLI binary from PATH or ~/.local/bin without executing anything."""
    found = shutil.which(cli_name)
    if found:
        return found
    local_cand = Path.home() / ".local" / "bin" / cli_name
    if local_cand.is_file() and os.access(str(local_cand), os.X_OK):
        return str(local_cand)
    return None


def probe_integrations(
    specs: Sequence[IntegrationSpec],
    *,
    domain: str = "",
    live: bool = False,
    timeout: int = 10,
    resolver: Callable[[str], str | None] = resolve_cli_binary,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, Any]]:
    """Return status rows for declared integrations (offline binary check by default; optional live probe)."""
    rows: list[dict[str, Any]] = []
    dom_filter = domain.strip().lower()
    for spec in specs:
        if dom_filter and spec.domain != dom_filter:
            continue
        exe = resolver(spec.cli)
        if not exe:
            rows.append(
                {
                    "id": spec.id,
                    "domain": spec.domain,
                    "display_name": spec.display_name,
                    "mode": spec.mode,
                    "sensitivity_max": spec.sensitivity_max,
                    "provider_runtime": spec.provider_runtime,
                    "cli": spec.cli,
                    "installed": False,
                    "status": "missing",
                    "detail": f"CLI '{spec.cli}' not found in PATH",
                }
            )
            continue

        status = "available"
        detail = "CLI found"
        if live and spec.health_cmd:
            cmd = [exe] + list(spec.health_cmd[1:])
            eff_timeout = max(2, min(30, int(timeout)))
            try:
                proc = runner(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=eff_timeout,
                    check=False,
                )
                if proc.returncode == 0:
                    status = "ok"
                    detail = "health check passed"
                else:
                    status = "error"
                    detail = f"health check exited {proc.returncode}"
            except subprocess.TimeoutExpired:
                status = "timeout"
                detail = f"health check timed out ({eff_timeout}s)"
            except OSError as exc:
                status = "error"
                detail = scrub_text(f"exec failed: {exc.strerror or exc}", 160)

        rows.append(
            {
                "id": spec.id,
                "domain": spec.domain,
                "display_name": spec.display_name,
                "mode": spec.mode,
                "sensitivity_max": spec.sensitivity_max,
                "provider_runtime": spec.provider_runtime,
                "cli": spec.cli,
                "installed": True,
                "status": status,
                "detail": detail,
            }
        )
    return rows


def render_agents_block(
    specs: Sequence[IntegrationSpec],
    domain_policies: dict[str, dict[str, Any]],
) -> str:
    """Render deterministic Markdown section describing all declared integrations (0 secrets)."""
    lines = [
        BEGIN_MARKER,
        "### AIWA Integration Hub (`config/integrations.yaml`)",
        "",
        "All declared connectors are indexed in one catalog. Run `hub_cli.py status` before assuming a connector is unavailable.",
        "",
        "| Domain | Connector | CLI | Mode | Max Sensitivity | Triggers |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for s in specs:
        tr = ", ".join(s.triggers[:4]) if s.triggers else "-"
        lines.append(
            f"| `{s.domain}` | {s.display_name} (`{s.id}`) | `{s.cli}` | `{s.mode}` | `{s.sensitivity_max}` | {tr} |"
        )
    if domain_policies:
        summary_bits = [f"`{k}` ({v.get('default_mode', 'read-only')})" for k, v in sorted(domain_policies.items())]
        lines += ["", "- **Domain defaults:** " + ", ".join(summary_bits) + "."]
    lines.append(END_MARKER)
    return "\n".join(lines) + "\n"


def update_marked_file(target: Path, block: str, *, apply: bool = False) -> dict[str, Any]:
    """Update or append BEGIN/END marked block in a Markdown file (dry-run by default; symlink-safe)."""
    if target.is_symlink() or target.parent.is_symlink():
        raise IntegrationRegistryError(f"refusing symlinked path: {target.name}")
    existing = _read_regular_text(target, max_bytes=MAX_REGISTRY_BYTES * 4) if target.exists() else ""
    b_count = existing.count(BEGIN_MARKER)
    e_count = existing.count(END_MARKER)
    if b_count > 1 or e_count > 1 or b_count != e_count:
        raise IntegrationRegistryError("malformed or duplicate AIWA-INTEGRATIONS markers in target file")
    b_idx = existing.find(BEGIN_MARKER)
    e_idx = existing.find(END_MARKER)
    if b_count == 1:
        if e_idx <= b_idx:
            raise IntegrationRegistryError("malformed AIWA-INTEGRATIONS marker order in target file")
        after_end = e_idx + len(END_MARKER)
        if after_end < len(existing) and existing[after_end] == "\n":
            after_end += 1
        updated = existing[:b_idx] + block + existing[after_end:]
        action = "replace"
    else:
        sep = "\n" if existing and not existing.endswith("\n\n") else ""
        if existing and not existing.endswith("\n"):
            sep = "\n\n"
        updated = existing + sep + block
        action = "append"

    changed = updated != existing
    if apply and changed:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(updated)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, 0o644)
            if target.is_symlink():
                raise IntegrationRegistryError(f"refusing to overwrite symlink: {target.name}")
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return {"path": str(target), "action": action, "changed": changed, "applied": bool(apply and changed)}
