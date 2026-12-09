"""Read-only v0.8 operations: multi-host sync discovery, milestone rollups, and preview-URL verification."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

KNOWN_SYNC_PROVIDERS = ("google-drive", "icloud", "onedrive", "dropbox", "syncthing")
SLUG_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", re.ASCII)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
DONE_STATUSES = {"done", "completed", "closed"}
EMPTY_BLOCKERS = {"", "none", "none.", "-", "—"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 15.0


def _classify_sync_provider(entry: Path) -> str | None:
    name = entry.name
    low = name.lower()
    if name.startswith("GoogleDrive") or name.startswith("Google Drive") or name == "My Drive":
        return "google-drive"
    if name in ("iCloud Drive", "com~apple~CloudDocs"):
        return "icloud"
    if low.startswith("onedrive"):
        return "onedrive"
    if low.startswith("dropbox"):
        return "dropbox"
    if low.startswith("syncthing") or low == "sync":
        return "syncthing"
    try:
        if not entry.is_symlink() and entry.is_dir() and (entry / ".stfolder").exists():
            return "syncthing"
    except OSError:
        return None
    return None


def _has_workspace_layout(folder: Path) -> bool:
    try:
        projects = folder / "10 Projects"
        system = folder / "99 System"
        return (
            not projects.is_symlink()
            and projects.is_dir()
            and not system.is_symlink()
            and system.is_dir()
        )
    except OSError:
        return False


def _find_workspace_candidates(base: Path) -> list[str]:
    found: list[str] = []
    if _has_workspace_layout(base):
        found.append(str(base))
    try:
        for child in sorted(base.iterdir(), key=lambda p: p.name):
            if child.is_symlink() or not child.is_dir():
                continue
            if _has_workspace_layout(child):
                found.append(str(child))
    except OSError:
        pass
    return found


def _probe_sync_candidate(provider: str, path: Path) -> dict | None:
    try:
        if path.is_symlink() or not path.is_dir():
            return None
        os.listdir(path)
    except OSError as exc:
        return {
            "provider": provider,
            "path": str(path),
            "accessible": False,
            "error": f"Sync folder permission or mount failure ({exc.__class__.__name__}).",
            "workspaceCandidates": [],
        }

    effective = path
    if provider == "google-drive":
        my_drive = path / "My Drive"
        try:
            if not my_drive.is_symlink() and my_drive.is_dir():
                os.listdir(my_drive)
                effective = my_drive
        except OSError as exc:
            return {
                "provider": provider,
                "path": str(my_drive),
                "accessible": False,
                "error": f"Sync folder permission or mount failure ({exc.__class__.__name__}).",
                "workspaceCandidates": [],
            }

    return {
        "provider": provider,
        "path": str(effective),
        "accessible": True,
        "error": None,
        "workspaceCandidates": _find_workspace_candidates(effective),
    }


def discover_sync_folders(
    search_root: Path | None = None,
    providers: list[str] | None = None,
) -> list[dict]:
    allowed = set(providers) if providers else set(KNOWN_SYNC_PROVIDERS)
    unknown = sorted(allowed - set(KNOWN_SYNC_PROVIDERS))
    if unknown:
        raise ValueError(f"Unknown sync provider(s): {', '.join(unknown)}")

    raw_candidates: list[tuple[str, Path]] = []
    if search_root is not None:
        if search_root.is_symlink() or not search_root.is_dir():
            raise ValueError(f"Search root must be a real directory: {search_root}")
        try:
            entries = sorted(search_root.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            return [{
                "provider": "unknown",
                "path": str(search_root),
                "accessible": False,
                "error": f"Cannot list search root ({exc.__class__.__name__}).",
                "workspaceCandidates": [],
            }]
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            provider = _classify_sync_provider(entry)
            if provider is not None and provider in allowed:
                raw_candidates.append((provider, entry))
    else:
        home = Path.home()
        cloud_storage = home / "Library" / "CloudStorage"
        if not cloud_storage.is_symlink() and cloud_storage.is_dir():
            try:
                for entry in sorted(cloud_storage.iterdir(), key=lambda p: p.name):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    provider = _classify_sync_provider(entry)
                    if provider is not None and provider in allowed:
                        raw_candidates.append((provider, entry))
            except OSError:
                pass
        icloud_docs = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
        if "icloud" in allowed and not icloud_docs.is_symlink() and icloud_docs.is_dir():
            raw_candidates.append(("icloud", icloud_docs))
        try:
            for entry in sorted(home.iterdir(), key=lambda p: p.name):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                provider = _classify_sync_provider(entry)
                if provider is not None and provider in allowed:
                    raw_candidates.append((provider, entry))
        except OSError:
            pass

    results: list[dict] = []
    seen_paths: set[str] = set()
    for provider, candidate in raw_candidates:
        probed = _probe_sync_candidate(provider, candidate)
        if probed is None or probed["path"] in seen_paths:
            continue
        seen_paths.add(probed["path"])
        results.append(probed)
    results.sort(key=lambda item: (item["provider"], item["path"]))
    return results


def _parse_frontmatter(text: str) -> dict[str, object]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, object] = {}
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
        line = lines[idx]
        if ":" not in line:
            continue
        key, _, raw_val = line.partition(":")
        key = key.strip().lower()
        val = raw_val.strip()
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            meta[key] = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()] if inner else []
        else:
            meta[key] = val.strip("'\"")
    return meta if end_idx is not None else {}


def _parse_task_counts(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"TASKS.md must be a regular file: {path}")
    open_count = 0
    done_count = 0
    headers: list[str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if headers is None:
            headers = [c.lower() for c in cells]
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if len(cells) < 2:
            continue
        row = {headers[i]: cells[i] for i in range(min(len(headers), len(cells)))}
        task_name = row.get("task") or cells[0]
        if not task_name or task_name.lower().startswith("example"):
            continue
        status = (row.get("status") or "open").strip().lower()
        if status in DONE_STATUSES:
            done_count += 1
        else:
            open_count += 1
    return open_count, done_count


def _parse_handoff_blocker(path: Path) -> str:
    if not path.exists():
        return ""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"HANDOFF.md must be a regular file: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("- Open questions or blockers:"):
            val = stripped.partition(":")[2].strip()
            return "" if val.lower() in EMPTY_BLOCKERS else val
    return ""


def _normalize_deps(raw_value: object) -> list[str]:
    if raw_value is None:
        return []
    if isinstance(raw_value, str):
        items = [part.strip() for part in raw_value.split(",") if part.strip()]
    elif isinstance(raw_value, list):
        items = [str(part).strip() for part in raw_value if str(part).strip()]
    else:
        return []
    result: list[str] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


def _find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    cycles: list[list[str]] = []
    seen_canonical: set[tuple[str, ...]] = set()
    state: dict[str, int] = {}
    stack: list[str] = []

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in graph:
                continue
            nxt_state = state.get(nxt, 0)
            if nxt_state == 0:
                dfs(nxt)
            elif nxt_state == 1:
                start = stack.index(nxt)
                ring = stack[start:]
                min_idx = ring.index(min(ring))
                canonical = tuple(ring[min_idx:] + ring[:min_idx])
                if canonical not in seen_canonical:
                    seen_canonical.add(canonical)
                    cycles.append(list(canonical) + [canonical[0]])
        stack.pop()
        state[node] = 2

    for node in sorted(graph):
        if state.get(node, 0) == 0:
            dfs(node)
    return cycles


def build_milestone_rollup(root: Path, *, milestone_filter: str | None = None) -> dict:
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Workspace root must be a real directory: {root}")
    projects_dir = root / "10 Projects"
    if projects_dir.is_symlink() or not projects_dir.is_dir():
        raise ValueError(f"Projects directory must be a real directory: {projects_dir}")

    all_projects: dict[str, dict] = {}
    omitted_confidential = 0
    for entry in sorted(projects_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            continue
        if entry.is_symlink() or not entry.is_dir():
            raise ValueError(f"Expected real project directory under 10 Projects: {entry}")
        slug = entry.name
        if not SLUG_RE.fullmatch(slug):
            continue

        project_md = entry / "PROJECT.md"
        meta: dict[str, object] = {}
        if project_md.exists():
            if project_md.is_symlink() or not project_md.is_file():
                raise ValueError(f"PROJECT.md must be a regular file: {project_md}")
            meta = _parse_frontmatter(project_md.read_text(encoding="utf-8"))

        if str(meta.get("sensitivity", "")).lower() == "confidential":
            omitted_confidential += 1
            continue

        cfg: dict[str, object] = {}
        project_json = entry / "project.json"
        if project_json.exists():
            if project_json.is_symlink() or not project_json.is_file():
                raise ValueError(f"project.json must be a regular file: {project_json}")
            loaded = json.loads(project_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded

        milestone = str(meta.get("milestone") or cfg.get("milestone") or "").strip() or "unassigned"
        fm_deps = _normalize_deps(meta.get("depends_on"))
        deps = fm_deps + [d for d in _normalize_deps(cfg.get("dependsOn")) if d not in fm_deps]
        open_tasks, done_tasks = _parse_task_counts(entry / "TASKS.md")
        blocker = _parse_handoff_blocker(entry / "HANDOFF.md")

        all_projects[slug] = {
            "slug": slug,
            "milestone": milestone,
            "dependsOn": deps,
            "openTasks": open_tasks,
            "doneTasks": done_tasks,
            "hasBlocker": bool(blocker),
            "blocker": blocker or None,
        }

    graph = {slug: info["dependsOn"] for slug, info in all_projects.items()}
    cycles = _find_cycles(graph)
    cycle_nodes = {node for cyc in cycles for node in cyc}

    missing_deps: list[dict[str, str]] = []
    for slug, info in sorted(all_projects.items()):
        missing = [dep for dep in info["dependsOn"] if dep not in all_projects]
        for dep in missing:
            missing_deps.append({"project": slug, "missingDependency": dep})
        upstream_incomplete = [
            dep
            for dep in info["dependsOn"]
            if dep in all_projects and (all_projects[dep]["openTasks"] > 0 or all_projects[dep]["hasBlocker"])
        ]
        info["missingDependencies"] = missing
        info["blockedBy"] = upstream_incomplete
        info["inCycle"] = slug in cycle_nodes
        if info["hasBlocker"] or missing or upstream_incomplete or info["inCycle"]:
            info["state"] = "blocked"
        elif info["openTasks"] == 0 and info["doneTasks"] > 0:
            info["state"] = "complete"
        elif info["openTasks"] > 0:
            info["state"] = "in-progress"
        else:
            info["state"] = "ready"

    grouped: dict[str, list[dict]] = {}
    for slug, info in sorted(all_projects.items()):
        if milestone_filter is not None and info["milestone"] != milestone_filter:
            continue
        grouped.setdefault(info["milestone"], []).append(info)

    milestones = []
    for name in sorted(grouped):
        items = grouped[name]
        open_total = sum(p["openTasks"] for p in items)
        done_total = sum(p["doneTasks"] for p in items)
        blocked_count = sum(1 for p in items if p["state"] == "blocked")
        if blocked_count > 0:
            m_status = "blocked"
        elif open_total == 0 and done_total > 0:
            m_status = "complete"
        elif open_total > 0:
            m_status = "in-progress"
        else:
            m_status = "ready"
        milestones.append({
            "milestone": name,
            "status": m_status,
            "projectCount": len(items),
            "blockedProjects": blocked_count,
            "openTasks": open_total,
            "doneTasks": done_total,
            "projects": items,
        })

    return {
        "projectCount": sum(m["projectCount"] for m in milestones),
        "omittedConfidentialCount": omitted_confidential,
        "missingDependencies": missing_deps,
        "dependencyCycles": cycles,
        "milestones": milestones,
    }


def render_milestone_markdown(rollup: dict) -> str:
    lines = [
        "# Cross-Project Milestone Rollup",
        "",
        f"- **Projects included:** {rollup['projectCount']}",
        f"- **Confidential projects omitted:** {rollup['omittedConfidentialCount']}",
        f"- **Missing dependencies:** {len(rollup['missingDependencies'])}",
        f"- **Dependency cycles:** {len(rollup['dependencyCycles'])}",
        "",
        "| Milestone | Status | Projects | Blocked | Open tasks | Done tasks |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in rollup["milestones"]:
        lines.append(
            f"| `{item['milestone']}` | {item['status']} | {item['projectCount']} | "
            f"{item['blockedProjects']} | {item['openTasks']} | {item['doneTasks']} |"
        )
    if rollup["dependencyCycles"]:
        lines.extend(["", "## Dependency Cycles", ""])
        for cyc in rollup["dependencyCycles"]:
            lines.append(f"- {' -> '.join(cyc)}")
    if rollup["missingDependencies"]:
        lines.extend(["", "## Missing Dependencies", ""])
        for entry in rollup["missingDependencies"]:
            lines.append(f"- `{entry['project']}` depends on missing `{entry['missingDependency']}`")
    return "\n".join(lines) + "\n"


def _validate_preview_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain embedded credentials.")
    if not host:
        raise ValueError(f"URL is missing a hostname: {url}")
    if scheme == "https":
        return parsed
    if scheme == "http" and host in LOOPBACK_HOSTS:
        return parsed
    raise ValueError("Only https:// URLs (or http:// loopback URLs for local testing) are allowed.")


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin_scheme: str, origin_netloc: str) -> None:
        super().__init__()
        self._origin_scheme = origin_scheme.lower()
        self._origin_netloc = origin_netloc.lower()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        parsed = _validate_preview_url(target)
        if parsed.scheme.lower() != self._origin_scheme or parsed.netloc.lower() != self._origin_netloc:
            raise ValueError(f"Refusing cross-origin or scheme-changing redirect to {target}")
        return super().redirect_request(req, fp, code, msg, headers, target)


def verify_preview_url(
    url: str,
    *,
    expect_markers: list[str] | None = None,
    expect_sha256: str | None = None,
    expect_file: Path | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict:
    parsed = _validate_preview_url(url)
    if timeout <= 0:
        raise ValueError("--timeout must be positive.")
    if max_bytes <= 0:
        raise ValueError("--max-bytes must be positive.")

    expected_digest = expect_sha256
    if expected_digest is not None and not SHA256_RE.fullmatch(expected_digest):
        raise ValueError("--expect-sha256 must be a 64-character lowercase hexadecimal digest.")
    if expect_file is not None:
        if expect_file.is_symlink() or not expect_file.is_file():
            raise ValueError(f"--expect-file must be a real regular file: {expect_file}")
        file_digest = hashlib.sha256(expect_file.read_bytes()).hexdigest()
        if expected_digest is not None and expected_digest != file_digest:
            raise ValueError("--expect-sha256 conflicts with --expect-file digest.")
        expected_digest = file_digest

    opener = urllib.request.build_opener(_SameOriginRedirectHandler(parsed.scheme, parsed.netloc))
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "aiwa-preview-verify/1"})

    status_code = None
    body = b""
    errors: list[str] = []
    try:
        with opener.open(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", resp.getcode())
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Response exceeded max size limit ({max_bytes} bytes).")
                chunks.append(chunk)
            body = b"".join(chunks)
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        errors.append(f"HTTP error status {exc.code}.")
    except urllib.error.URLError as exc:
        errors.append(f"Network error: {exc.reason}")
    except ValueError as exc:
        errors.append(str(exc))

    actual_sha256 = hashlib.sha256(body).hexdigest() if not errors else None
    checks: dict[str, bool] = {"http200": status_code == 200 and not errors}

    if not errors and status_code != 200:
        errors.append(f"Expected HTTP 200, got {status_code}.")

    if not errors and expected_digest is not None:
        digest_ok = actual_sha256 == expected_digest
        checks["sha256"] = digest_ok
        if not digest_ok:
            errors.append(f"SHA-256 mismatch: expected {expected_digest}, got {actual_sha256}.")

    if not errors and expect_markers:
        decoded = body.decode("utf-8", errors="replace")
        missing = [marker for marker in expect_markers if marker not in decoded]
        checks["markers"] = not missing
        if missing:
            errors.append(f"Missing expected marker(s): {', '.join(missing)}")

    return {
        "ok": not errors,
        "url": url,
        "statusCode": status_code,
        "contentLength": len(body) if not errors else 0,
        "sha256": actual_sha256,
        "expectedSha256": expected_digest,
        "checks": checks,
        "errors": errors,
    }
