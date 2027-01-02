"""Read-only v0.8 operations: multi-host sync discovery, milestone rollups, and preview-URL verification."""

from __future__ import annotations

from . import deploy
from . import markdown_docs
import json
import os
from pathlib import Path
import re

KNOWN_SYNC_PROVIDERS = ("google-drive", "icloud", "onedrive", "dropbox", "syncthing")
UNTRUSTED_SCOPE_DIRS = ("00 Inbox", "10 Projects", "20 Library", "30 Templates", "90 Archive", "99 System")
SLUG_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", re.ASCII)
EMPTY_BLOCKERS = {"", "none", "none.", "none recorded", "none recorded.", "-", "—"}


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
    if search_root is None:
        raise ValueError("Select one sync search root explicitly.")
    _check_path_ancestors(search_root)
    if search_root.is_symlink() or not search_root.is_dir():
        raise ValueError(f"Search root must be a real directory: {search_root}")
    try:
        entries = sorted(search_root.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        return [{
            "provider": "unknown",
            "path": ".",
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
    results: list[dict] = []
    seen_paths: set[str] = set()
    for provider, candidate in raw_candidates:
        probed = _probe_sync_candidate(provider, candidate)
        if probed is None or probed["path"] in seen_paths:
            continue
        seen_paths.add(probed["path"])
        probed["path"] = str(Path(probed["path"]).relative_to(search_root))
        probed["workspaceCandidates"] = [str(Path(value).relative_to(search_root)) for value in probed["workspaceCandidates"]]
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


def _check_path_ancestors(path):
    path = Path(path)
    if any(parent.is_symlink() for parent in (path, *path.absolute().parents)):
        raise ValueError("Selected path must not pass through a symlink.")


def read_project_scope(path, *, root: Path | None = None):
    path = Path(path)
    _check_path_ancestors(path)
    if not path.is_file():
        raise ValueError("Select a regular project scope JSON file.")
    if root is not None:
        root_path = Path(root)
        _check_path_ancestors(root_path)
        for sub_name in UNTRUSTED_SCOPE_DIRS:
            sub_dir = root_path / sub_name
            if sub_dir.exists() and deploy.paths_overlap(sub_dir, path):
                raise ValueError("Keep the project scope file outside project and inbox directories.")
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate project in scope file.")
            result[key] = value
        return result
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(data, dict):
        raise ValueError("Expected a mapping of project slugs to verified scope entries.")
    for slug, entry in data.items():
        if not SLUG_RE.fullmatch(slug):
            raise ValueError("Invalid project slug in scope file.")
        if isinstance(entry, str):
            continue
        if not isinstance(entry, dict) or entry.keys() - {"sensitivity", "previewUrl"}:
            raise ValueError("Invalid project scope entry.")
        if not isinstance(entry.get("sensitivity"), str):
            raise ValueError("A project scope entry requires a sensitivity class.")
        if "previewUrl" in entry:
            deploy.validate_https_url(entry["previewUrl"], label="approved preview URL")
    return data


def _selected_project(root, slug, scope):
    entry_scope = scope.get(slug)
    classification = entry_scope.get("sensitivity") if isinstance(entry_scope, dict) else entry_scope
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or classification not in ("public", "personal"):
        raise ValueError("Project is outside the authorized scope.")
    entry = root / "10 Projects" / slug
    _check_path_ancestors(entry)
    if not entry.is_dir():
        raise ValueError("Selected project directory is unavailable.")
    project_md = entry / "PROJECT.md"
    if project_md.is_symlink() or not project_md.is_file():
        raise ValueError("Selected project passport is unavailable.")
    with project_md.open(encoding="utf-8") as handle:
        lines = []
        for line in handle:
            lines.append(line)
            if len(lines) == 1 and line.strip() != "---":
                break
            if len(lines) > 1 and line.strip() == "---":
                break
    meta = _parse_frontmatter("".join(lines))
    declarations = [line for line in lines if line.lstrip().lower().startswith("sensitivity:")]
    if declarations and (len(declarations) != 1 or meta.get("sensitivity") != classification):
        raise ValueError("Project passport conflicts with the selected scope.")
    return entry, meta


def _parse_task_counts(path):
    if not path.exists():
        return 0, 0
    if path.is_symlink() or not path.is_file():
        raise ValueError("Selected task list must be a regular file.")
    items, counts = markdown_docs.parse_tasks_text(path.read_text(encoding="utf-8"))
    return len(items) - counts["done"], counts["done"]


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


def validate_milestone_name(raw_value: str) -> str:
    if not isinstance(raw_value, str):
        raise ValueError("Invalid milestone filter.")
    clean = raw_value.strip()
    if not clean or any(ch in clean for ch in ("\r", "\n", "\x00")):
        raise ValueError("Invalid milestone filter.")
    if clean != "unassigned" and not SLUG_RE.fullmatch(clean.lower().replace(".", "-")):
        raise ValueError("Invalid milestone filter.")
    return clean


def build_milestone_rollup(root: Path, *, projects, scope, milestone_filter: str | None = None) -> dict:
    _check_path_ancestors(root)
    if milestone_filter is not None:
        milestone_filter = validate_milestone_name(milestone_filter)
    if not root.is_dir():
        raise ValueError(f"Workspace root must be a real directory: {root}")
    projects_dir = root / "10 Projects"
    if projects_dir.is_symlink() or not projects_dir.is_dir():
        raise ValueError(f"Projects directory must be a real directory: {projects_dir}")

    all_projects: dict[str, dict] = {}
    if not projects:
        raise ValueError("Select at least one project.")
    for slug in dict.fromkeys(projects):
        entry, meta = _selected_project(root, slug, scope)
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

        if not SLUG_RE.fullmatch(milestone.lower().replace(".", "-")):
            milestone = "unassigned"
        all_projects[slug] = {
            "slug": slug,
            "milestone": milestone,
            "dependsOn": deps,
            "openTasks": open_tasks,
            "doneTasks": done_tasks,
            "hasBlocker": bool(blocker),

        }

    graph = {slug: [dep for dep in info["dependsOn"] if dep in all_projects] for slug, info in all_projects.items()}
    cycles = _find_cycles(graph)
    cycle_nodes = {node for cyc in cycles for node in cyc}

    missing_deps: list[dict[str, str]] = []
    for slug, info in sorted(all_projects.items()):
        unknown = any(dep not in all_projects for dep in info["dependsOn"])
        info["dependsOn"] = graph[slug]
        missing = ["outside selected scope"] if unknown else []
        if unknown:
            missing_deps.append({"project": slug, "missingDependency": "outside selected scope"})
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
    included_slugs: set[str] = set()
    for slug, info in sorted(all_projects.items()):
        if milestone_filter is not None and info["milestone"] != milestone_filter:
            continue
        included_slugs.add(slug)
        grouped.setdefault(info["milestone"], []).append(info)

    if milestone_filter is not None:
        missing_deps = [item for item in missing_deps if item["project"] in included_slugs]
        cycles = [cyc for cyc in cycles if any(node in included_slugs for node in cyc)]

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
        "missingDependencies": missing_deps,
        "dependencyCycles": cycles,
        "milestones": milestones,
    }


def render_milestone_markdown(rollup: dict) -> str:
    lines = [
        "# Cross-Project Milestone Rollup",
        "",
        f"- **Projects included:** {rollup['projectCount']}",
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


def verify_project_preview(root, slug, scope, build_dir):
    project, _ = _selected_project(root, slug, scope)
    entry_scope = scope[slug]
    approved_url = entry_scope.get("previewUrl") if isinstance(entry_scope, dict) else None
    if not approved_url:
        raise ValueError("No preview target is approved for the selected project.")
    deploy.validate_https_url(approved_url, label="approved preview URL")
    record = deploy.read_deploy_record(project)
    preview = record.get("preview") if record else None
    if not preview or not preview.get("url") or not preview.get("urlVerified"):
        raise ValueError("Select a project with a previously verified HTTPS preview.")
    if preview["url"] != approved_url:
        raise ValueError("Recorded preview URL differs from the approved project target.")
    _check_path_ancestors(build_dir)
    manifest = deploy.build_manifest(build_dir)
    if manifest["buildDigest"] != preview["buildDigest"]:
        raise ValueError("Selected build differs from the recorded preview.")
    try:
        deploy.verify_published_url(approved_url, manifest)
    except (ValueError, OSError):
        raise ValueError("Recorded preview could not be verified against the selected build.") from None
    return {"ok": True, "project": slug, "buildDigest": manifest["buildDigest"], "fileCount": manifest["fileCount"]}
