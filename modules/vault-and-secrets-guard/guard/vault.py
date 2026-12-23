"""Zero-custom-crypto `age` encrypted vault wrapper & secret-free metadata index.

Design invariants:
- Delegates all cryptography exclusively to the standard `age` binary.
- Never writes decrypted secrets to temporary disk files or prints secret values.
- Refuses to render `.env` inside any Git repository or cloud-synced folder.
- Exports a strictly secret-free `vault-index.json` for AI agents to audit expiry & rotation.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import urlparse

from guard.patterns import (
    atomic_write_0600,
    check_regular_non_symlink,
    detect_git_or_sync_ancestor,
    fingerprint_secret,
    is_symlink,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
VALID_AUTH_MODES = ("static_token", "oidc", "oauth_cli", "github_app")


def _validate_renew_url(raw: Any) -> str | None:
    """Validate optional renew_url: must be clean https:// with no credentials, query, or fragment."""
    if not isinstance(raw, str) or not raw.strip():
        return "renew_url must be a non-empty https:// URL"
    url = raw.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return "renew_url must use https:// with a valid host"
    if parsed.username or parsed.password:
        return "renew_url must not contain embedded credentials"
    if parsed.query or parsed.fragment:
        return "renew_url must not include query parameters or fragments"
    return None


def _parse_date(raw: Any) -> datetime.date | None:
    if not isinstance(raw, str) or not DATE_RE.match(raw):
        return None
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        return None


def validate_vault_payload(data: Any) -> list[str]:
    problems: list[str] = []
    if not isinstance(data, dict) or data.get("schema") != "aiwa-vault-v1":
        return ["vault payload must be an object with schema='aiwa-vault-v1'"]
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return ["vault payload must contain a non-empty 'entries' list"]
    seen: set[str] = set()
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            problems.append(f"entry {idx}: expected object")
            continue
        eid = str(entry.get("id") or "").strip()
        label = eid or f"entry {idx}"
        if not eid:
            problems.append(f"{label}: missing id")
        elif eid in seen:
            problems.append(f"{label}: duplicate id")
        else:
            seen.add(eid)
        env_var = str(entry.get("env_var") or "").strip()
        if not ENV_VAR_RE.match(env_var):
            problems.append(f"{label}: invalid env_var '{env_var}' (expected UPPER_SNAKE_CASE)")
        if not isinstance(entry.get("value"), str) or not entry["value"]:
            problems.append(f"{label}: non-empty string 'value' required")
        if entry.get("rotated_at") and _parse_date(entry["rotated_at"]) is None:
            problems.append(f"{label}: rotated_at must be YYYY-MM-DD")
        if entry.get("expires_at") and _parse_date(entry["expires_at"]) is None:
            problems.append(f"{label}: expires_at must be YYYY-MM-DD")
        if entry.get("renew_url") is not None:
            url_err = _validate_renew_url(entry["renew_url"])
            if url_err:
                problems.append(f"{label}: {url_err}")
        if entry.get("scopes") is not None:
            scopes = entry["scopes"]
            if not isinstance(scopes, list) or not all(
                isinstance(s, str) and s.strip() for s in scopes
            ):
                problems.append(f"{label}: scopes must be a list of non-empty strings")
        if entry.get("owner_hub") is not None and (
            not isinstance(entry["owner_hub"], str) or not entry["owner_hub"].strip()
        ):
            problems.append(f"{label}: owner_hub must be a non-empty string")
        if entry.get("auth_mode") is not None and entry["auth_mode"] not in VALID_AUTH_MODES:
            problems.append(f"{label}: auth_mode must be one of {', '.join(VALID_AUTH_MODES)}")
    return problems


def build_secret_free_index(
    data: dict[str, Any],
    *,
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """Generate a strictly secret-free metadata index for AI agent rotation checks."""
    ref_today = today or datetime.date.today()
    rows: list[dict[str, Any]] = []
    expired_count = 0
    expiring_30d_count = 0

    for entry in data.get("entries", []):
        exp_raw = entry.get("expires_at")
        exp_dt = _parse_date(exp_raw) if exp_raw else None
        if exp_dt is None:
            rot_status = "no_expiry"
            days_until = None
        else:
            days_until = (exp_dt - ref_today).days
            if days_until < 0:
                rot_status = "expired"
                expired_count += 1
            elif days_until <= 30:
                rot_status = "expiring_30d"
                expiring_30d_count += 1
            else:
                rot_status = "ok"

        # Strictly omit `value` — expose only non-reversible 12-char SHA-256 fingerprint
        row: dict[str, Any] = {
            "id": str(entry["id"]),
            "env_var": str(entry["env_var"]),
            "provider": str(entry.get("provider") or "generic"),
            "target": str(entry.get("target") or "default"),
            "owner_hub": str(entry["owner_hub"]).strip() if entry.get("owner_hub") else None,
            "auth_mode": str(entry.get("auth_mode") or "static_token"),
            "scopes": [str(s).strip() for s in entry.get("scopes", [])] if entry.get("scopes") else [],
            "renew_url": str(entry["renew_url"]).strip() if entry.get("renew_url") else None,
            "rotated_at": entry.get("rotated_at"),
            "expires_at": exp_raw,
            "days_until_expiry": days_until,
            "rotation_status": rot_status,
            "fingerprint": fingerprint_secret(str(entry["value"])),
        }
        rows.append(row)

    return {
        "schema": "aiwa-vault-index-v1",
        "secret_values_included": False,
        "generated_for_date": ref_today.isoformat(),
        "entry_count": len(rows),
        "expired_count": expired_count,
        "expiring_30d_count": expiring_30d_count,
        "entries": rows,
    }


def check_index_expiry(
    index_path: Path,
    *,
    warn_days: int = 14,
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """Read-only expiry & renewal-card report over a strictly secret-free vault-index.json."""
    if warn_days < 0:
        raise ValueError("warn_days must be >= 0")
    check_regular_non_symlink(index_path)
    data = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "aiwa-vault-index-v1":
        raise ValueError("index must be an object with schema='aiwa-vault-index-v1'")
    if data.get("secret_values_included") is not False:
        raise ValueError("refusing index without secret_values_included=false")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ValueError("index must contain an 'entries' list")

    ref_today = today or datetime.date.today()
    expired: list[dict[str, Any]] = []
    expiring_soon: list[dict[str, Any]] = []
    ok_entries: list[dict[str, Any]] = []
    no_expiry: list[dict[str, Any]] = []
    static_token_count = 0

    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("index entries must be objects")
        if "value" in entry:
            raise ValueError("refusing index containing plaintext 'value' field")
        auth_mode = str(entry.get("auth_mode") or "static_token")
        if auth_mode == "static_token":
            static_token_count += 1
        exp_raw = entry.get("expires_at")
        exp_dt = _parse_date(exp_raw) if exp_raw else None
        card = {
            "id": str(entry.get("id") or ""),
            "env_var": str(entry.get("env_var") or ""),
            "provider": str(entry.get("provider") or "generic"),
            "target": str(entry.get("target") or "default"),
            "owner_hub": entry.get("owner_hub"),
            "auth_mode": auth_mode,
            "scopes": list(entry.get("scopes") or []),
            "renew_url": entry.get("renew_url"),
            "expires_at": exp_raw,
            "days_until_expiry": (exp_dt - ref_today).days if exp_dt is not None else None,
        }
        if exp_dt is None:
            card["status"] = "no_expiry"
            no_expiry.append(card)
        else:
            days_left = card["days_until_expiry"]
            assert days_left is not None
            if days_left < 0:
                card["status"] = "expired"
                expired.append(card)
            elif days_left <= warn_days:
                card["status"] = "expiring_soon"
                expiring_soon.append(card)
            else:
                card["status"] = "ok"
                ok_entries.append(card)

    renewal_cards = sorted(
        [*expired, *expiring_soon],
        key=lambda c: (c["days_until_expiry"] if c["days_until_expiry"] is not None else 99999, c["id"]),
    )
    return {
        "schema": "aiwa-vault-expiry-report-v1",
        "read_only": True,
        "secret_values_included": False,
        "checked_date": ref_today.isoformat(),
        "warn_days": warn_days,
        "entry_count": len(entries),
        "static_token_count": static_token_count,
        "expired_count": len(expired),
        "expiring_soon_count": len(expiring_soon),
        "ok_count": len(ok_entries),
        "no_expiry_count": len(no_expiry),
        "ok": len(expired) == 0 and len(expiring_soon) == 0,
        "renewal_cards": renewal_cards,
    }


def render_expiry_text(report: dict[str, Any]) -> str:
    lines = [
        f"Vault Expiry Check ({report['checked_date']}, warn <= {report['warn_days']}d)",
        f"Entries: {report['entry_count']} (static_token={report['static_token_count']}) | "
        f"Expired: {report['expired_count']} | Expiring soon: {report['expiring_soon_count']} | "
        f"OK: {report['ok_count']} | No expiry: {report['no_expiry_count']}",
    ]
    cards = report.get("renewal_cards", [])
    if not cards:
        lines.append("All tracked tokens are outside the renewal warning window.")
        return "\n".join(lines)
    lines.append("\nRenewal Cards (zero secret values):")
    for c in cards:
        hub = f" hub={c['owner_hub']}" if c.get("owner_hub") else ""
        scopes = ", ".join(c["scopes"]) if c.get("scopes") else "unspecified"
        url = c.get("renew_url") or "not set"
        lines.append(
            f"  - [{c['status'].upper()}] {c['env_var']} ({c['provider']}{hub}): "
            f"expires={c['expires_at']} ({c['days_until_expiry']}d)\n"
            f"    scopes: {scopes}\n"
            f"    renew_url: {url}"
        )
    return "\n".join(lines)


def _resolve_age_bin(age_bin: str) -> str:
    candidate = Path(age_bin)
    if candidate.is_file():
        return str(candidate)
    resolved = shutil.which(age_bin)
    if not resolved:
        raise RuntimeError(
            f"age binary '{age_bin}' not found in PATH. Install age (https://age-encryption.org) "
            "or pass --age-bin /path/to/age."
        )
    return resolved


def encrypt_vault(
    plaintext_json: Path,
    vault_path: Path,
    recipients_file: Path,
    index_path: Path | None = None,
    *,
    age_bin: str = "age",
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """Encrypt structured vault JSON via `age` stdin pipe and emit secret-free index."""
    check_regular_non_symlink(plaintext_json)
    check_regular_non_symlink(recipients_file)
    raw_bytes = plaintext_json.read_bytes()
    data = json.loads(raw_bytes.decode("utf-8"))
    problems = validate_vault_payload(data)
    if problems:
        raise ValueError("; ".join(problems))

    age_exe = _resolve_age_bin(age_bin)
    proc = subprocess.run(
        [age_exe, "--encrypt", "--recipients-file", str(recipients_file)],
        input=raw_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"age encrypt failed (rc={proc.returncode}): {err}")

    atomic_write_0600(vault_path, proc.stdout)
    index_obj = build_secret_free_index(data, today=today)
    if index_path is not None:
        index_bytes = (json.dumps(index_obj, indent=2) + "\n").encode("utf-8")
        index_path.parent.mkdir(parents=True, exist_ok=True)
        if is_symlink(index_path):
            raise ValueError(f"refusing symlink index path: {index_path}")
        index_path.write_bytes(index_bytes)
    return {
        "vault_path": str(vault_path),
        "index_path": str(index_path) if index_path else None,
        "entry_count": index_obj["entry_count"],
        "expired_count": index_obj["expired_count"],
        "expiring_30d_count": index_obj["expiring_30d_count"],
    }


def _quote_env_value(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def render_env_from_vault(
    vault_path: Path,
    identity_file: Path,
    output_env: Path,
    *,
    target: str = "default",
    age_bin: str = "age",
) -> dict[str, Any]:
    """Decrypt vault in memory via `age` and render a 0600 .env strictly outside Git/sync."""
    check_regular_non_symlink(vault_path)
    check_regular_non_symlink(identity_file)
    unsafe_reason = detect_git_or_sync_ancestor(output_env)
    if unsafe_reason is not None:
        raise ValueError(
            f"refusing to write plaintext .env inside protected location ({unsafe_reason}): {output_env}"
        )

    age_exe = _resolve_age_bin(age_bin)
    proc = subprocess.run(
        [age_exe, "--decrypt", "--identity", str(identity_file), str(vault_path)],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"age decrypt failed (rc={proc.returncode}): {err}")

    data = json.loads(proc.stdout.decode("utf-8"))
    problems = validate_vault_payload(data)
    if problems:
        raise ValueError("; ".join(problems))

    lines = ["# Generated by AIWA Vault & Secrets Guard (0600, keep strictly outside Git and cloud sync)"]
    rendered_vars: list[str] = []
    for entry in data["entries"]:
        entry_target = str(entry.get("target") or "default")
        if target != "all" and entry_target != target:
            continue
        env_var = str(entry["env_var"])
        lines.append(f"{env_var}={_quote_env_value(str(entry['value']))}")
        rendered_vars.append(env_var)

    atomic_write_0600(output_env, ("\n".join(lines) + "\n").encode("utf-8"))
    # Return ONLY variable names, never values
    return {
        "output_env": str(output_env),
        "target": target,
        "rendered_count": len(rendered_vars),
        "rendered_vars": rendered_vars,
    }
