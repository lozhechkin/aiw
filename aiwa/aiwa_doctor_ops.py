"""Workspace doctor, drive discovery, deploy summary, and setup operations for AIWA CLI."""

import os
from pathlib import Path
import shutil
import subprocess

from . import deploy
from . import workspace_ops

from . import aiworkspace as _aw
from .aiworkspace import (
    _validate_workspace,
    active_project,
    check,
    clone_project,
    ensure_claude_md,
    format_project_config,
    github_url,
    init,
    is_valid_checkout,
    iter_project_dirs,
    lookup_checkout,
    new_project,
    parse_handoff,
    project_repository,
    project_slug,
    projects_directory,
    read_project_config,
    record_checkout,
    require_directory,
    write_verified_text,
)


def _probe_drive_candidate(path):
    try:
        if path.is_symlink() or not path.is_dir():
            return None
        os.listdir(path)
    except OSError as error:
        return {
            "path": str(path),
            "accessible": False,
            "error": f"Drive folder permission or mount failure ({error.__class__.__name__}).",
        }
    my_drive = path / "My Drive"
    try:
        if not my_drive.is_symlink() and my_drive.is_dir():
            os.listdir(my_drive)
            return {"path": str(my_drive), "accessible": True, "error": None}
    except OSError as error:
        return {
            "path": str(my_drive),
            "accessible": False,
            "error": f"Drive folder permission or mount failure ({error.__class__.__name__}).",
        }
    return {"path": str(path), "accessible": True, "error": None}


def discover_drive_paths(search_root=None):
    candidates = []
    if search_root is not None:
        require_directory(search_root)
        try:
            entries = sorted(search_root.iterdir())
        except OSError as error:
            return [{
                "path": str(search_root),
                "accessible": False,
                "error": f"Cannot list search root ({error.__class__.__name__}).",
            }]
        for entry in entries:
            if (entry.name.startswith("GoogleDrive")
                    or entry.name.startswith("Google Drive")
                    or entry.name == "My Drive"):
                candidates.append(entry)
    else:
        home = Path.home()
        cloud_storage = home / "Library" / "CloudStorage"
        try:
            if not cloud_storage.is_symlink() and cloud_storage.is_dir():
                for entry in sorted(cloud_storage.iterdir()):
                    if entry.name.startswith("GoogleDrive"):
                        candidates.append(entry)
        except OSError as error:
            return [{
                "path": str(cloud_storage),
                "accessible": False,
                "error": f"Cannot list CloudStorage ({error.__class__.__name__}).",
            }]
        for fixed in (Path("/Volumes/GoogleDrive"), home / "Google Drive"):
            if fixed.exists():
                candidates.append(fixed)
        if os.name == "nt":
            for letter in "GHIJKLMNOPQRSTUVWXYZ":
                drive_root = Path(f"{letter}:\\My Drive")
                if drive_root.exists():
                    candidates.append(drive_root)
    results = []
    seen = set()
    for candidate in candidates:
        probed = _probe_drive_candidate(candidate)
        if probed is not None and probed["path"] not in seen:
            seen.add(probed["path"])
            results.append(probed)
    return results


def check_github_remote(url):
    github_url(url)
    if not shutil.which("git"):
        raise ValueError("Install Git before checking remote GitHub access.")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--heads", "--", url],
            capture_output=True, text=True, env=env, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Git timed out or failed while checking remote GitHub access.") from None
    if result.returncode:
        raise ValueError(
            "Git could not read the remote GitHub repository. "
            "Check Git credentials or gh auth status and repository permissions."
        )


def _inspect_deploy_stage(stage, *, root=None, inspect_local=True):
    if stage is None:
        return None
    target_dir = stage.get("targetDir")
    local_status = "none"
    if target_dir is not None and not inspect_local:
        local_status = "not_checked"
    elif target_dir is not None:
        try:
            validated_target = deploy.validate_recorded_target_dir(
                root, target_dir, "deploy target directory"
            )
            manifest = deploy.build_manifest(validated_target)
            local_status = "verified" if manifest["buildDigest"] == stage["buildDigest"] else "drifted"
        except (OSError, ValueError):
            local_status = "invalid"
    return {
        "date": stage["date"],
        "buildDigest": stage["buildDigest"],
        "commitSha": stage.get("commitSha"),
        "targetDir": target_dir,
        "url": stage.get("url"),
        "localVerified": stage["localVerified"],
        "urlVerified": stage["urlVerified"],
        "localStatus": local_status,
    }


def _summarize_deploy_status(project, *, inspect_local=True):
    record = deploy.read_deploy_record(project)
    if record is None:
        return {
            "configured": False,
            "preview": None,
            "production": None,
            "inSync": False,
            "recordedDigestsMatch": False,
            "pendingHandoff": None,
        }
    workspace_root = project.parent.parent
    preview = _inspect_deploy_stage(
        record.get("preview"), root=workspace_root, inspect_local=inspect_local
    )
    production = _inspect_deploy_stage(
        record.get("production"), root=workspace_root, inspect_local=inspect_local
    )
    recorded_digests_match = (
        preview is not None
        and production is not None
        and preview["buildDigest"] == production["buildDigest"]
    )
    pending = record.get("pendingHandoff")
    return {
        "configured": True,
        "preview": preview,
        "production": production,
        "inSync": recorded_digests_match and preview["localStatus"] == production["localStatus"] == "verified",
        "recordedDigestsMatch": recorded_digests_match,
        "pendingHandoff": pending.get("stage") if isinstance(pending, dict) else None,
    }


def _doctor_repair_hints(failures, warnings):
    hints = []
    seen = set()
    for level, items in (("error", failures), ("warning", warnings)):
        for text in items:
            low = text.lower()
            hint = None
            if "active project does not exist" in low:
                hint = "Inspect 10 Projects and 99 System/ACTIVE_PROJECT. Restore the missing project with 'project-restore <root> <slug>' or correct the marker to an existing project slug, then run doctor again."
            elif "recorded checkout is invalid" in low:
                hint = "Re-clone or verify the local repository outside the synced workspace with 'clone <root> <slug> <dest>'."
            elif "deploy target is drifted" in low or "deploy target is invalid" in low:
                hint = "Compare the recorded build and target contents. Preserve operator edits and verify the intended target before any new deployment."
            elif "deploy handoff pending recovery" in low:
                hint = "Re-run the interrupted deploy command with the same source build to complete handoff recovery."
            elif "git is required" in low or "git unavailable" in low:
                hint = "Install Git and confirm 'git --version' succeeds before enabling GitHub workflows."
            elif "sync folder permission" in low or "cannot list search root" in low:
                hint = "Confirm the sync client (Google Drive, iCloud, OneDrive, Dropbox, or Syncthing) is running and the folder is readable, then re-run 'discover-sync --search-root <dir>'."
            elif "drive folder permission" in low or "mount failure" in low:
                hint = "Confirm Google Drive for desktop is signed in and mounted locally, then re-run 'discover-drive'."
            elif "handoff pending verified result" in low:
                hint = "Record a verified result and next action with 'handoff <root> <slug>' or 'close <root> <slug>'."
            elif "missing" in low or "expected a real directory" in low or "expected a regular file" in low:
                hint = "Preview non-destructive workspace repair with 'upgrade <root> --dry-run' (or initialize a new folder with 'init')."
            elif "github" in low:
                hint = "Pass an HTTPS URL 'https://github.com/<owner>/<repo>' and verify GitHub credentials with 'gh auth status'."
            if hint is None or hint in seen:
                continue
            seen.add(hint)
            hints.append({"level": level, "issue": text, "hint": hint})
    return hints


def doctor(root, workspace_parent, require_git=False, discover_drive=False,
           drive_search_root=None, github=None, check_remote=False,
           return_report=False, include_hints=False,
           sync_search_root=None, sync_providers=None):
    failures = []
    warnings = []
    messages = []

    def emit(line):
        messages.append(line)
        if not return_report:
            print(line)

    if root is not None:
        try:
            count = _validate_workspace(root)
            emit(f"Workspace layout is valid ({count} project(s)).")
            selected = active_project(root)
            if selected is not None:
                emit(f"Active project: {selected}")
            for project in iter_project_dirs(root):
                handoff = parse_handoff(project / "HANDOFF.md")
                if not handoff["Last verified result"]:
                    msg = f"Handoff pending verified result: {project.name}"
                    warnings.append(msg)
                    emit(msg)
                recorded = lookup_checkout(root, project.name)
                if recorded is not None:
                    valid = is_valid_checkout(recorded, project_repository(project))
                    state = "verified" if valid else "invalid"
                    emit(f"Checkout ({project.name}): {state} ({recorded})")
                    if not valid:
                        failures.append(f"Recorded checkout is invalid for {project.name}: {recorded}")
                deploy_info = _summarize_deploy_status(project)
                if deploy_info["configured"]:
                    for stage_name in ("preview", "production"):
                        stage = deploy_info[stage_name]
                        if stage is None:
                            continue
                        short_digest = stage["buildDigest"][:12]
                        emit(
                            f"Deploy {stage_name} ({project.name}): {short_digest} "
                            f"(local={stage['localStatus']}, urlVerified={stage['urlVerified']})"
                        )
                        if stage["localStatus"] in ("drifted", "invalid"):
                            failures.append(
                                f"Recorded {stage_name} deploy target is {stage['localStatus']} "
                                f"for {project.name}: {stage['targetDir']}"
                            )
                    if deploy_info["pendingHandoff"] is not None:
                        pending_stage = deploy_info["pendingHandoff"]
                        emit(f"Deploy handoff pending recovery ({project.name}): {pending_stage}")
                        failures.append(
                            f"Interrupted {pending_stage} deploy handoff pending recovery for {project.name}."
                        )
        except (OSError, ValueError) as error:
            failures.append(str(error))
    if workspace_parent is not None:
        try:
            require_directory(workspace_parent)
            emit(f"Workspace parent available: {workspace_parent}")
        except ValueError as error:
            failures.append(str(error))
    git = shutil.which("git")
    git_msg = "Git available." if git else "Git unavailable. Install Git before using GitHub."
    emit(git_msg)
    if not git:
        warnings.append(git_msg)
    if require_git and not git:
        failures.append("Git is required for this setup.")
    if discover_drive:
        try:
            drives = discover_drive_paths(drive_search_root)
            if not drives:
                emit("No local Google Drive for desktop folder detected.")
            for entry in drives:
                if entry["accessible"]:
                    emit(f"Drive path available: {entry['path']}")
                else:
                    failures.append(f"{entry['error']} Path: {entry['path']}")
        except (OSError, ValueError) as error:
            failures.append(str(error))
    if sync_providers and sync_search_root is None:
        failures.append("--sync-provider requires --sync-search-root.")
    if sync_search_root is not None:
        try:
            folders = workspace_ops.discover_sync_folders(
                search_root=sync_search_root,
                providers=sync_providers,
            )
            if not folders:
                emit("No local synced folders detected.")
            for entry in folders:
                if entry["accessible"]:
                    ws_note = (
                        f" (workspaces: {len(entry['workspaceCandidates'])})"
                        if entry["workspaceCandidates"]
                        else ""
                    )
                    emit(f"Sync folder available [{entry['provider']}]: {entry['path']}{ws_note}")
                else:
                    failures.append(f"[{entry['provider']}] {entry['error']} Path: {entry['path']}")
        except (OSError, ValueError) as error:
            failures.append(str(error))
    if check_remote and github is None:
        failures.append("--check-remote requires --github.")
    if github is not None:
        try:
            github_url(github)
            emit("GitHub URL format valid.")
            if check_remote:
                check_github_remote(github)
                emit("GitHub remote access verified.")
        except ValueError as error:
            failures.append(str(error))

    hints = _doctor_repair_hints(failures, warnings) if (include_hints or return_report) else []
    if return_report:
        return {
            "ok": not failures,
            "messages": messages,
            "warnings": warnings,
            "failures": failures,
            "hints": hints,
        }
    if include_hints and hints:
        print("Repair hints (read-only):")
        for item in hints:
            print(f"- [{item['level']}] {item['hint']}")
    if failures:
        raise ValueError(" ".join(failures))


def setup(root, slug, github=None, destination=None, claude_md=False, allow_in_git=False, goal=None, constraints=None):
    project_slug(slug)
    if github is not None:
        github_url(github)
    require_directory(root.parent)
    if (
        not allow_in_git
        and not root.is_symlink()
        and root.is_dir()
        and (root / ".git").exists()
        and not (root / "10 Projects").is_dir()
    ):
        raise ValueError(
            f"Refusing to initialize AIWorkspace inside an existing Git repository ({root}). "
            f"Keep your workspace outside active code repos (e.g. 'aiwa setup ~/AIWorkspace {slug} --github <url> --checkout {root}'), "
            "or pass --allow-in-git if you intentionally want to version the workspace itself."
        )
    existing_checkout = False
    if destination is not None:
        if github is None:
            raise ValueError("--checkout requires --github.")
        if not shutil.which("git"):
            raise ValueError("Install Git before using --checkout.")
        require_directory(destination.parent)
        if destination.resolve().is_relative_to(root.resolve()):
            raise ValueError("Keep Git clones outside the synced workspace.")
        if destination.exists() or destination.is_symlink():
            require_directory(destination)
            if not is_valid_checkout(destination, github):
                raise ValueError(
                    f"Existing checkout must be a Git root with a commit and origin matching {github} (with or without .git)."
                )
            existing_checkout = True
    if not root.is_symlink() and (not root.exists() or (root.is_dir() and not any(root.iterdir()))):
        init(root, claude_md=claude_md)
    elif not root.is_symlink() and root.is_dir() and (
        ((root / "AGENTS.md").is_file() and not (root / "AGENTS.md").is_symlink())
        or (allow_in_git and (root / ".git").exists())
    ):
        if not (root / "AGENTS.md").exists() and not (root / "AGENTS.md").is_symlink():
            write_verified_text(root / "AGENTS.md", _aw.template("AGENTS.md"))
        for name in _aw.DIRECTORIES:
            subdir = root / name
            if not subdir.exists() and not subdir.is_symlink():
                subdir.mkdir()
                write_verified_text(subdir / ".gitkeep", "")
    check(root)
    if claude_md:
        ensure_claude_md(root)
    project = projects_directory(root) / slug
    if not project.exists():
        new_project(root, slug, github)
    else:
        existing_repo = project_repository(project)
        if github is not None:
            if existing_repo is not None and existing_repo != github:
                raise ValueError("Project already links to a different GitHub repository.")
            link = project / "REPOSITORY"
            if not link.exists() and not link.is_symlink():
                write_verified_text(link, github + "\n")
        target_repo = github if github is not None else existing_repo
        config_file = project / "project.json"
        existing_cfg = read_project_config(project) if config_file.exists() else None
        existing_inbox = existing_cfg.get("inbox") if existing_cfg is not None else None
        if existing_cfg is None or existing_cfg["repository"] != target_repo:
            write_verified_text(
                config_file,
                format_project_config(slug, target_repo, inbox=existing_inbox, existing=existing_cfg),
                overwrite=True,
            )
    if goal is not None or constraints:
        import datetime
        from . import aiwa_session_ops as _so
        proj_file = project / "PROJECT.md"
        proj_text = proj_file.read_text(encoding="utf-8")
        new_text = proj_text
        if goal is not None:
            clean_goal = _aw._validate_single_line_text(goal, "--goal")
            placeholder = "Describe the outcome this project exists to deliver."
            if placeholder in new_text:
                new_text = new_text.replace(placeholder, clean_goal, 1)
        if constraints:
            today = datetime.date.today().isoformat()
            for raw_c in constraints:
                clean_c = _aw._validate_single_line_text(raw_c, "--constraint")
                planned = _so._plan_project_decision_update(new_text, today, clean_c)
                if planned is not None:
                    new_text = planned
        if new_text != proj_text:
            write_verified_text(proj_file, new_text, overwrite=True)
    if destination is not None:
        if existing_checkout:
            ok_id, reason_id, _roots = _aw.check_checkout_identity(project, destination)
            if not ok_id:
                raise ValueError(
                    f"Existing checkout at {destination} failed Git identity check ({reason_id}) for project '{slug}'. "
                    f"Use 'aiwa checkout-rebind {root} {slug} {destination} --force' if replacing the repository intentionally."
                )
            record_checkout(root, slug, destination)
            _aw._persist_checkout_root_commits(project, destination)
            print(f"Existing checkout verified: {destination}")
        else:
            clone_project(root, slug, destination)
    check(root)
