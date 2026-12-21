"""Strictly read-only host secrets hygiene auditor.

Checks:
1. File permissions on .env / key / credential files (flags modes looser than 0600).
2. Duplicate secret values across files using truncated SHA-256 fingerprints ONLY
   (never prints, stores, or returns plaintext secret values).
3. Secret-like files accidentally tracked in Git (`git ls-files`, read-only).
4. Symlinks skipped safely and reported.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
from typing import Any

from guard.patterns import (
    MAX_SCAN_BYTES,
    SENSITIVE_KEY_HINTS,
    fingerprint_secret,
    is_secret_filename,
    is_symlink,
    parse_env_assignments,
)

SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"})


def _check_git_tracked_secrets(repo_dir: Path) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    if not (repo_dir / ".git").exists():
        return findings
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return findings
    for rel in res.stdout.splitlines():
        rel = rel.strip()
        if not rel:
            continue
        candidate = repo_dir / rel
        if is_secret_filename(candidate):
            findings.append(
                {
                    "kind": "git_tracked_secret_file",
                    "severity": "critical",
                    "repo": str(repo_dir),
                    "path": rel,
                    "hint": "Remove from Git index (`git rm --cached`), add to .gitignore, and rotate credentials.",
                }
            )
    return findings


def audit_secrets(
    roots: list[Path],
    git_repos: list[Path] | None = None,
) -> dict[str, Any]:
    """Run strictly read-only host secrets audit; never returns secret values."""
    checked_files = 0
    permission_warnings: list[dict[str, Any]] = []
    symlink_notes: list[str] = []
    git_findings: list[dict[str, Any]] = []
    fingerprint_map: dict[str, list[dict[str, str]]] = {}

    for root in roots:
        root = root.expanduser()
        if not root.exists():
            continue
        if is_symlink(root):
            symlink_notes.append(str(root))
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in sorted(dirnames) if d not in SKIP_DIRS]
            base = Path(dirpath)
            for fname in sorted(filenames):
                fpath = base / fname
                try:
                    st = os.lstat(fpath)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode):
                    if is_secret_filename(fpath):
                        symlink_notes.append(str(fpath))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if not is_secret_filename(fpath):
                    continue

                checked_files += 1
                mode = stat.S_IMODE(st.st_mode)
                if os.name != "nt" and (mode & 0o077) != 0:
                    permission_warnings.append(
                        {
                            "kind": "loose_permissions",
                            "severity": "warning",
                            "path": str(fpath),
                            "current_mode": f"{mode:04o}",
                            "recommended_mode": "0600",
                        }
                    )

                # Inspect .env files for duplicate non-empty sensitive values via hash fingerprint only
                low = fpath.name.lower()
                if (low == ".env" or low.startswith(".env.") or low.endswith(".env")) and st.st_size <= MAX_SCAN_BYTES:
                    try:
                        content = fpath.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    for key, val in parse_env_assignments(content):
                        if len(val) < 8:
                            continue
                        if not any(h in key.upper() for h in SENSITIVE_KEY_HINTS):
                            continue
                        fp = fingerprint_secret(val)
                        fingerprint_map.setdefault(fp, []).append({"file": str(fpath), "key": key})

    # Detect duplicates appearing in >1 distinct file
    duplicate_findings: list[dict[str, Any]] = []
    for fp, occurrences in sorted(fingerprint_map.items()):
        distinct_files = sorted({o["file"] for o in occurrences})
        if len(distinct_files) > 1:
            duplicate_findings.append(
                {
                    "kind": "duplicate_secret_across_files",
                    "severity": "info",
                    "fingerprint": fp,
                    "occurrences": occurrences,
                    "hint": "Consolidate into a single encrypted vault source so rotation updates one place.",
                }
            )

    for repo in git_repos or []:
        repo_path = repo.expanduser()
        if repo_path.is_dir() and not is_symlink(repo_path):
            git_findings.extend(_check_git_tracked_secrets(repo_path))

    ok = not git_findings and not permission_warnings
    return {
        "schema": "aiwa-secrets-audit-v1",
        "read_only": True,
        "ok": ok,
        "checked_secret_files": checked_files,
        "permission_warnings": permission_warnings,
        "duplicate_secrets": duplicate_findings,
        "git_tracked_secrets": git_findings,
        "skipped_symlinks": symlink_notes,
    }


def render_audit_text(report: dict[str, Any]) -> str:
    lines = [
        f"AIWA Secrets Audit (read-only) — status={'OK' if report['ok'] else 'WARNINGS'}",
        f"Checked secret files: {report['checked_secret_files']} | "
        f"Permission warnings: {len(report['permission_warnings'])} | "
        f"Git-tracked secrets: {len(report['git_tracked_secrets'])} | "
        f"Duplicate fingerprints: {len(report['duplicate_secrets'])}",
    ]
    for w in report["permission_warnings"]:
        lines.append(
            f"  [WARN] loose permissions ({w['current_mode']} -> {w['recommended_mode']}): {w['path']}"
        )
    for g in report["git_tracked_secrets"]:
        lines.append(f"  [CRIT] git-tracked secret file: {g['path']} (repo: {g['repo']})")
    for d in report["duplicate_secrets"]:
        locs = ", ".join(f"{o['key']}@{Path(o['file']).name}" for o in d["occurrences"])
        lines.append(f"  [INFO] duplicate secret {d['fingerprint']}: {locs}")
    return "\n".join(lines)
