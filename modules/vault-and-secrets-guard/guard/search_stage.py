"""Sanitized Markdown search-staging mirror (fail-closed sensitivity & secret stripping).

Prepares a clean read-only mirror of Markdown notes for local FTS, MCP, or RAG search tools:
- Fails closed on `confidential`, `secret`, or unknown `sensitivity:` frontmatter.
- Strips `access:` frontmatter blocks (multi-line or scalar) completely.
- Redacts high-confidence inline tokens and private key blocks (`[REDACTED_SECRET]`).
- Refuses symlinks and never modifies source files.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from typing import Any

from guard.patterns import MAX_SCAN_BYTES, is_symlink, redact_inline_secrets

MARKER_FILENAME = ".aiwa-search-stage-marker"
ALLOWED_BY_MAX = {
    "public": frozenset({"public"}),
    "personal": frozenset({"public", "personal"}),
}
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", "raw"})
FRONTMATTER_RE = re.compile(r"\A---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|\Z)")


def _parse_and_strip_frontmatter(text: str) -> tuple[str | None, str, bool]:
    """Return (sensitivity, cleaned_text_without_access_block, stripped_access_flag). Fail-closed: missing frontmatter -> None."""
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None, text, False

    fm_lines = m.group(1).splitlines()
    sensitivity: str | None = None
    kept_lines: list[str] = []
    stripped_access = False
    skipping_access_block = False

    for line in fm_lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if skipping_access_block:
            if stripped == "" or indent > 0 or stripped.startswith("- "):
                continue
            skipping_access_block = False

        if indent == 0 and re.match(r"^access\s*:", line):
            stripped_access = True
            skipping_access_block = True
            continue

        if indent == 0:
            sm = re.match(r"^sensitivity\s*:\s*(.*)$", line)
            if sm:
                raw_val = sm.group(1).strip().strip("\"'").lower()
                sensitivity = raw_val or None
        kept_lines.append(line)

    rest = text[m.end() :]
    rebuilt = "---\n" + "\n".join(kept_lines) + "\n---\n" + rest
    return sensitivity, rebuilt, stripped_access


def stage_sanitized_search_mirror(
    source_dir: Path,
    target_dir: Path,
    *,
    max_sensitivity: str = "personal",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build a sanitized Markdown mirror for local search indexing."""
    if max_sensitivity not in ALLOWED_BY_MAX:
        raise ValueError(f"max_sensitivity must be one of {sorted(ALLOWED_BY_MAX)} (got {max_sensitivity!r})")
    allowed_tiers = ALLOWED_BY_MAX[max_sensitivity]

    source_dir = source_dir.expanduser().resolve()
    target_dir = target_dir.expanduser().resolve()
    if not source_dir.is_dir() or is_symlink(source_dir):
        raise ValueError(f"source_dir must be an existing non-symlink directory: {source_dir}")
    if source_dir == target_dir or source_dir in target_dir.parents or target_dir in source_dir.parents:
        raise ValueError("source_dir and target_dir must not overlap")

    # Safety guard: only write/prune inside an empty directory or one already carrying our marker
    if not dry_run:
        if target_dir.exists():
            if is_symlink(target_dir) or not target_dir.is_dir():
                raise ValueError(f"target_dir must be a regular directory: {target_dir}")
            existing = list(target_dir.iterdir())
            if existing and not (target_dir / MARKER_FILENAME).is_file():
                raise ValueError(
                    f"refusing to write into non-empty directory lacking {MARKER_FILENAME}: {target_dir}"
                )
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / MARKER_FILENAME).write_text("aiwa-search-stage-v1\n", encoding="utf-8")

    staged_rel_paths: set[str] = set()
    copied = 0
    skipped_sensitivity = 0
    stripped_access_files = 0
    redacted_inline_count = 0
    skipped_symlinks = 0

    for dirpath, dirnames, filenames in os.walk(source_dir, followlinks=False):
        dirnames[:] = [d for d in sorted(dirnames) if d not in SKIP_DIRS]
        base = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.lower().endswith((".md", ".txt")):
                continue
            fpath = base / fname
            st = os.lstat(fpath)
            if stat.S_ISLNK(st.st_mode):
                skipped_symlinks += 1
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SCAN_BYTES:
                continue

            raw_text = fpath.read_text(encoding="utf-8", errors="ignore")
            sensitivity, stripped_text, had_access = _parse_and_strip_frontmatter(raw_text)
            if sensitivity not in allowed_tiers:
                skipped_sensitivity += 1
                continue

            sanitized_text, n_redacted = redact_inline_secrets(stripped_text)
            if had_access:
                stripped_access_files += 1
            redacted_inline_count += n_redacted

            rel = fpath.relative_to(source_dir).as_posix()
            staged_rel_paths.add(rel)
            copied += 1
            if not dry_run:
                out_path = target_dir / rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(sanitized_text, encoding="utf-8")

    removed_stale = 0
    if not dry_run and target_dir.is_dir():
        for existing_file in sorted(target_dir.rglob("*")):
            if existing_file.is_dir() or existing_file.name == MARKER_FILENAME:
                continue
            rel = existing_file.relative_to(target_dir).as_posix()
            if rel not in staged_rel_paths:
                existing_file.unlink()
                removed_stale += 1

    return {
        "schema": "aiwa-search-stage-v1",
        "dry_run": dry_run,
        "source_dir": str(source_dir),
        "target_dir": str(target_dir),
        "max_sensitivity": max_sensitivity,
        "copied": copied,
        "skipped_sensitivity": skipped_sensitivity,
        "stripped_access_files": stripped_access_files,
        "redacted_inline_secrets": redacted_inline_count,
        "skipped_symlinks": skipped_symlinks,
        "removed_stale": removed_stale,
    }
