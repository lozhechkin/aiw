"""Project and handoff archive/restore operations for AIWA CLI."""

import datetime
import errno
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from . import deploy
from . import markdown_docs
from . import status_cards

from . import aiworkspace as _aw
from .aiworkspace import (
    PROJECT_FILES,
    _check_no_symlink_ancestors,
    _checkout_key,
    _checkout_registry_location,
    _parse_handoff_text,
    _read_checkout_registry,
    _validate_checkout_registry_target,
    _validate_workspace,
    _validate_workspace_layout,
    _write_checkout_entry,
    active_project,
    is_valid_checkout,
    iter_project_dirs,
    project_repository,
    project_slug,
    remove_checkout,
    require_directory,
    require_file,
    validate_iso_date,
    write_verified_text,
)


def parse_handoff(path):
    require_file(path)
    return _parse_handoff_text(path.read_text(encoding="utf-8"))


def parse_tasks(path):
    require_file(path)
    return markdown_docs.parse_tasks_text(path.read_text(encoding="utf-8"))


def _write_handoff_archive(root, slug, content, fields, date_str=None, *, newline=None):
    parsed_field_date = status_cards.parse_handoff_date(fields["Date"])
    if date_str is not None:
        chosen_date = validate_iso_date(date_str)
    elif parsed_field_date is not None:
        chosen_date = parsed_field_date
    else:
        chosen_date = datetime.date.today().isoformat()
    archive_dir = root / "90 Archive" / slug
    if archive_dir.is_symlink():
        raise ValueError(f"Expected a real directory: {archive_dir}")
    if archive_dir.exists() and not archive_dir.is_dir():
        raise ValueError(f"Expected a real directory: {archive_dir}")
    archive_dir.mkdir(exist_ok=True)
    require_directory(archive_dir)
    prefix = f"HANDOFF-{chosen_date}"
    existing_for_date = []
    for entry in sorted(archive_dir.iterdir()):
        if entry.name == f"{prefix}.md" or (
            entry.name.startswith(f"{prefix}-") and entry.name.endswith(".md")
        ):
            if entry.is_symlink():
                raise ValueError(f"Expected a regular file: {entry}")
            parsed = _parse_handoff_archive_name(entry.name)
            if parsed is None:
                if _HANDOFF_NUMERIC_CANDIDATE_RE.fullmatch(entry.name):
                    raise ValueError(f"Invalid archived handoff filename: {entry.name}")
                continue
            require_file(entry)
            existing_for_date.append((parsed[1], entry))
    existing_for_date.sort(key=lambda item: item[0])
    for _, existing_file in existing_for_date:
        with existing_file.open(encoding="utf-8", newline=newline) as handle:
            if handle.read() == content:
                return existing_file, False
    next_seq = (existing_for_date[-1][0] + 1) if existing_for_date else 1
    suffix = "" if next_seq == 1 else f"-{next_seq}"
    candidate = archive_dir / f"HANDOFF-{chosen_date}{suffix}.md"
    if candidate.is_symlink() or candidate.exists():
        raise ValueError(f"Expected a regular file: {candidate}")
    write_verified_text(candidate, content, newline=newline)
    return candidate, True


def archive_handoff(root, slug, date_str=None):
    project_slug(slug)
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    handoff_file = project / "HANDOFF.md"
    require_file(handoff_file)
    content = handoff_file.read_text(encoding="utf-8")
    fields = _parse_handoff_text(content)
    if not fields["Last verified result"]:
        raise ValueError("Cannot archive an empty handoff; record a verified result first.")
    candidate, created = _write_handoff_archive(root, slug, content, fields, date_str=date_str)
    if created:
        print(f"Handoff archived: {candidate}")
    else:
        print(f"Handoff already archived: {candidate}")
    return candidate


def _snapshot_project_tree(base_dir, *, action="archive"):
    require_directory(base_dir)
    dirs = []
    files = {}
    def fail_traversal(error):
        raise error

    for current_root, dirnames, filenames in os.walk(base_dir, topdown=True, followlinks=False, onerror=fail_traversal):
        dirnames.sort()
        filenames.sort()
        current_path = Path(current_root)
        for name in dirnames:
            entry = current_path / name
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Cannot {action} project containing symlink or non-directory: {entry}")
            dirs.append(entry.relative_to(base_dir).as_posix())
        for name in filenames:
            entry = current_path / name
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Cannot {action} project containing symlink or special file: {entry}")
            digest = hashlib.sha256()
            with entry.open("rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
            files[entry.relative_to(base_dir).as_posix()] = digest.hexdigest()
    return sorted(dirs), files


def _next_project_archive_destination(root, slug, chosen_date):
    archive_parent = root / "90 Archive" / slug
    if archive_parent.is_symlink():
        raise ValueError(f"Expected a real directory: {archive_parent}")
    if archive_parent.exists() and not archive_parent.is_dir():
        raise ValueError(f"Expected a real directory: {archive_parent}")
    max_seq = 0
    if archive_parent.exists():
        prefix = f"project-{chosen_date}"
        for entry in sorted(archive_parent.iterdir()):
            if entry.name == prefix or entry.name.startswith(f"{prefix}-"):
                if entry.is_symlink():
                    raise ValueError(f"Archive destination cannot be a symlink: {entry}")
                if not entry.is_dir():
                    raise ValueError(f"Expected a directory for archived project snapshot: {entry}")
                parsed = _parse_project_archive_name(entry.name)
                if parsed is None:
                    raise ValueError(f"Invalid archived project snapshot directory name: {entry.name}")
                if parsed[1] > max_seq:
                    max_seq = parsed[1]
    next_seq = max_seq + 1
    suffix = "" if next_seq == 1 else f"-{next_seq}"
    candidate = archive_parent / f"project-{chosen_date}{suffix}"
    if candidate.is_symlink():
        raise ValueError(f"Archive destination cannot be a symlink: {candidate}")
    if candidate.exists():
        raise ValueError(f"Archive destination already exists: {candidate}")
    return archive_parent, candidate


def _inspect_checkout_for_removal(root, slug):
    reg_path, _ = _checkout_registry_location()
    if reg_path.is_symlink() or reg_path.parent.is_symlink():
        raise ValueError(f"Checkout registry cannot use a symlink: {reg_path}")
    if reg_path.exists():
        if reg_path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Keep local state outside the synced workspace.")
        require_directory(reg_path.parent)
    entries = _read_checkout_registry(strict=True)
    raw = entries.get(_checkout_key(root, slug))
    return Path(raw) if raw else None


def archive_project(root, slug, date_str=None, dry_run=False):
    project_slug(slug)
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists() and not project.is_symlink():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)

    before_dirs, before_files = _snapshot_project_tree(project)
    archive_parent, destination = _next_project_archive_destination(root, slug, chosen_date)
    active_matches = active_project(root) == slug
    recorded_checkout = _inspect_checkout_for_removal(root, slug)

    if dry_run:
        return {
            "project": slug,
            "dryRun": True,
            "archived": False,
            "source": str(project),
            "destination": str(destination),
            "date": chosen_date,
            "fileCount": len(before_files),
            "directoryCount": len(before_dirs),
            "willClearActiveProject": active_matches,
            "willRemoveCheckoutEntry": recorded_checkout is not None,
            "preservedCheckoutPath": str(recorded_checkout) if recorded_checkout else None,
        }

    archive_parent.mkdir(exist_ok=True)
    require_directory(archive_parent)
    # A sibling on the source volume keeps the captured tree available for
    # rollback even when the archive itself is on a different device.
    holding = None
    source_copy = None
    staged = None
    published = False
    marker = root / "99 System" / "ACTIVE_PROJECT"
    cleared_active = False
    try:
        try:
            os.rename(project, destination)
            published = True
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            holding = Path(tempfile.mkdtemp(prefix=".project-archive-", dir=project.parent))
            source_copy = holding / "project"
            os.rename(project, source_copy)
            staged = Path(tempfile.mkdtemp(prefix=".project-copy-", dir=archive_parent))
            shutil.copytree(source_copy, staged / "project", symlinks=True)
            if _snapshot_project_tree(staged / "project") != (before_dirs, before_files):
                raise ValueError(f"Staged archive verification failed: {project}")
            if destination.exists() or destination.is_symlink():
                raise ValueError(f"Archive destination has become occupied: {destination}")
            os.rename(staged / "project", destination)
            published = True
            staged.rmdir()
            staged = None
        if _snapshot_project_tree(destination) != (before_dirs, before_files):
            raise ValueError(f"Archive readback verification failed: {destination}")
        if source_copy is not None and _snapshot_project_tree(source_copy) != (before_dirs, before_files):
            raise ValueError(f"Project changed while its archive was being copied: {project}")
        if project.exists() or project.is_symlink():
            raise ValueError(f"Project path was recreated during archive: {project}")
        if active_matches and marker.exists() and not marker.is_symlink():
            marker_bytes = marker.read_bytes()
            if marker_bytes.decode("utf-8").strip() == slug:
                marker.unlink()
                cleared_active = True
        removed_checkout = _aw.remove_checkout(root, slug)
    except BaseException:
        previous = source_copy if source_copy is not None else destination
        if (published or source_copy is not None) and previous.exists() and not project.exists() and not project.is_symlink():
            os.rename(previous, project)
            if published and previous != destination and _snapshot_project_tree(destination) == (before_dirs, before_files):
                deploy._remove_retired_backup(destination)
        if cleared_active and not marker.exists() and not marker.is_symlink():
            with marker.open("xb") as handle:
                handle.write(marker_bytes)
        if holding is not None and not any(holding.iterdir()):
            holding.rmdir()
        raise
    finally:
        if staged is not None:
            deploy._remove_retired_backup(staged)
    if holding is not None:
        deploy._remove_retired_backup(holding)
    after_dirs, after_files = before_dirs, before_files
    remaining_projects = _validate_workspace(root)
    return {
        "project": slug,
        "dryRun": False,
        "archived": True,
        "source": str(project),
        "destination": str(destination),
        "date": chosen_date,
        "fileCount": len(after_files),
        "directoryCount": len(after_dirs),
        "clearedActiveProject": cleared_active,
        "checkoutRegistryRemoved": removed_checkout,
        "preservedCheckoutPath": str(recorded_checkout) if recorded_checkout else None,
        "remainingProjectCount": remaining_projects,
    }


_PROJECT_SNAPSHOT_NAME_RE = re.compile(
    r"project-(\d{4}-\d{2}-\d{2})(?:-([2-9]|[1-9]\d+))?", re.ASCII
)
_HANDOFF_SNAPSHOT_NAME_RE = re.compile(
    r"HANDOFF-(\d{4}-\d{2}-\d{2})(?:-([2-9]|[1-9]\d+))?\.md", re.ASCII
)
_HANDOFF_NUMERIC_CANDIDATE_RE = re.compile(
    r"HANDOFF-\d{4}-\d{2}-\d{2}(?:-\d+)?\.md", re.ASCII
)


def _parse_project_archive_name(name):
    if not isinstance(name, str):
        return None
    match = _PROJECT_SNAPSHOT_NAME_RE.fullmatch(name)
    if not match:
        return None
    date_part, seq_part = match.groups()
    try:
        validate_iso_date(date_part)
    except ValueError:
        return None
    seq = 1 if seq_part is None else int(seq_part)
    return date_part, seq


def _parse_handoff_archive_name(name):
    if not isinstance(name, str):
        return None
    match = _HANDOFF_SNAPSHOT_NAME_RE.fullmatch(name)
    if not match:
        return None
    date_part, seq_part = match.groups()
    try:
        validate_iso_date(date_part)
    except ValueError:
        return None
    seq = 1 if seq_part is None else int(seq_part)
    return date_part, seq


def _verify_archive_subtree(base_dir):
    require_directory(base_dir)

    def fail_traversal(error):
        raise error

    for current_root, dirnames, filenames in os.walk(
        base_dir, topdown=True, followlinks=False, onerror=fail_traversal
    ):
        dirnames.sort()
        filenames.sort()
        current_path = Path(current_root)
        for name in dirnames:
            entry = current_path / name
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Archive entry cannot be a symlink or non-directory: {entry}")
        for name in filenames:
            entry = current_path / name
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Archive entry cannot be a symlink or special file: {entry}")


def _collect_handoff_archives(root, slug, *, verified=False):
    archive_parent = root / "90 Archive" / slug
    if not archive_parent.exists() and not archive_parent.is_symlink():
        return []
    if not verified:
        _verify_archive_subtree(archive_parent)
    candidates = []
    for entry in sorted(archive_parent.iterdir()):
        if entry.is_dir():
            if _HANDOFF_NUMERIC_CANDIDATE_RE.fullmatch(entry.name):
                raise ValueError(f"Expected a regular file for archived handoff: {entry}")
            continue
        parsed = _parse_handoff_archive_name(entry.name)
        if parsed is None:
            if _HANDOFF_NUMERIC_CANDIDATE_RE.fullmatch(entry.name):
                raise ValueError(f"Invalid archived handoff filename: {entry.name}")
            continue
        candidates.append((parsed[0], parsed[1], entry))
    candidates.sort(key=lambda item: (item[0], item[1], item[2].name))
    return candidates


def _validate_workspace_for_restore(root, target_slug, *, replace_active=False, allow_missing_active=False):
    _check_no_symlink_ancestors(root)
    _validate_workspace_layout(root)
    count = 0
    for project in iter_project_dirs(root):
        for name in PROJECT_FILES:
            require_file(project / name)
        project_repository(project)
        deploy.read_deploy_record(project)
        count += 1
    marker = root / "99 System" / "ACTIVE_PROJECT"
    if marker.exists() or marker.is_symlink():
        require_file(marker)
        active_slug = project_slug(marker.read_text(encoding="utf-8").strip())
        target = root / "10 Projects" / active_slug
        if target.exists() or target.is_symlink():
            require_directory(target)
        elif active_slug != target_slug and not replace_active and not allow_missing_active:
            raise ValueError(f"Active project does not exist: {active_slug}")
    return count


def _inspect_project_snapshot(snap_dir, slug):
    dirs, files = _snapshot_project_tree(snap_dir, action="restore")
    for name in PROJECT_FILES:
        require_file(snap_dir / name)
    (snap_dir / "PROJECT.md").read_text(encoding="utf-8")
    parse_tasks(snap_dir / "TASKS.md")
    repo = project_repository(snap_dir, expected_slug=slug)
    deploy.read_deploy_record(snap_dir, expected_slug=slug)
    handoff = parse_handoff(snap_dir / "HANDOFF.md")
    return dirs, files, repo, handoff


def _collect_project_archive_snapshots(root, slug, *, verified=False):
    archive_parent = root / "90 Archive" / slug
    if not archive_parent.exists() and not archive_parent.is_symlink():
        return []
    if not verified:
        _verify_archive_subtree(archive_parent)
    candidates = []
    for entry in sorted(archive_parent.iterdir()):
        if not entry.is_dir():
            if entry.name.startswith("project-"):
                raise ValueError(f"Expected a directory for archived project snapshot: {entry}")
            continue
        parsed = _parse_project_archive_name(entry.name)
        if parsed is None:
            if entry.name.startswith("project-"):
                raise ValueError(f"Invalid archived project snapshot directory name: {entry.name}")
            continue
        candidates.append((parsed[0], parsed[1], entry))
    candidates.sort(key=lambda item: (item[0], item[1], item[2].name))
    return candidates


def _inspect_checkout_for_registration(root, slug):
    _validate_checkout_registry_target(root)
    entries = _read_checkout_registry(strict=True)
    raw = entries.get(_checkout_key(root, slug))
    return Path(raw) if raw else None


def list_project_archives(root, slug):
    project_slug(slug)
    _validate_workspace_for_restore(root, slug, allow_missing_active=True)
    active_exists = (root / "10 Projects" / slug).is_dir()
    candidates = _collect_project_archive_snapshots(root, slug)
    snapshots = []
    for snap_date, seq, entry in candidates:
        dirs, files, repo, handoff = _inspect_project_snapshot(entry, slug)
        raw_result = handoff["Last verified result"]
        snapshots.append({
            "snapshot": entry.name,
            "date": snap_date,
            "sequence": seq,
            "path": entry.relative_to(root).as_posix(),
            "fileCount": len(files),
            "directoryCount": len(dirs),
            "repository": repo,
            "lastUpdated": status_cards.parse_handoff_date(handoff.get("Date", "")),
            "lastVerifiedResult": status_cards.shareable_text(raw_result) if raw_result else None,
        })
    return {
        "project": slug,
        "activeExists": active_exists,
        "snapshotCount": len(snapshots),
        "snapshots": snapshots,
    }


def format_project_archives_text(data):
    if not data["snapshots"]:
        return f"No archived project snapshots for {data['project']}."
    state = "active project exists" if data["activeExists"] else "no active project"
    lines = [f"Archived snapshots for {data['project']} ({data['snapshotCount']}, {state}):"]
    for item in data["snapshots"]:
        result_note = item["lastVerifiedResult"] or "no verified result recorded"
        lines.append(
            f"- {item['snapshot']} ({item['path']}, {item['fileCount']} file(s)): {result_note}"
        )
    return "\n".join(lines)


def restore_project(root, slug, snapshot=None, *, select=False, checkout=None, dry_run=False):
    project_slug(slug)
    if snapshot is not None and _parse_project_archive_name(snapshot) is None:
        raise ValueError(
            "Use an archived project snapshot name formatted as project-YYYY-MM-DD or project-YYYY-MM-DD-N (N >= 2)."
        )
    _validate_workspace_for_restore(root, slug, replace_active=bool(select))
    destination = root / "10 Projects" / slug
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Project already exists in 10 Projects: {slug}")

    candidates = _collect_project_archive_snapshots(root, slug)
    if snapshot is not None:
        matched = [item for item in candidates if item[2].name == snapshot]
        if not matched:
            raise ValueError(f"Archived project snapshot does not exist: {snapshot}")
        snap_date, _, source = matched[0]
    else:
        if not candidates:
            raise ValueError(f"No archived project snapshots exist for: {slug}")
        if len(candidates) > 1:
            names = ", ".join(item[2].name for item in candidates)
            raise ValueError(
                f"Multiple archived snapshots exist for {slug} ({names}); "
                "pass --snapshot <name> (or inspect with --list)."
            )
        snap_date, _, source = candidates[0]

    before_dirs, before_files, expected_repo, _ = _inspect_project_snapshot(source, slug)

    def _verify_checkout_dir(candidate):
        _check_no_symlink_ancestors(candidate, f"Expected a real checkout directory: {candidate}")
        if not candidate.is_dir() or (candidate / ".git").is_symlink():
            raise ValueError(f"Expected a real checkout directory: {candidate}")
        resolved = candidate.resolve()
        if resolved.is_relative_to(root.resolve()):
            raise ValueError("Keep Git clones outside the synced workspace.")
        if expected_repo is None:
            raise ValueError(
                f"Cannot register --checkout for local-only project without a repository: {slug}"
            )
        if not is_valid_checkout(resolved, expected_repo):
            raise ValueError(f"Checkout is missing or failed Git verification for {slug}: {candidate}")
        return resolved

    resolved_checkout = None
    prior_checkout = None
    if checkout is not None:
        resolved_checkout = _verify_checkout_dir(checkout)
        prior_checkout = _inspect_checkout_for_registration(root, slug)

    marker = root / "99 System" / "ACTIVE_PROJECT"
    prior_marker_bytes = None

    if dry_run:
        return {
            "project": slug,
            "snapshot": source.name,
            "date": snap_date,
            "dryRun": True,
            "restored": False,
            "source": str(source),
            "destination": str(destination),
            "fileCount": len(before_files),
            "directoryCount": len(before_dirs),
            "repository": expected_repo,
            "willSelectActiveProject": bool(select),
            "willRegisterCheckout": resolved_checkout is not None,
            "checkoutPath": str(resolved_checkout) if resolved_checkout is not None else None,
        }

    holding = None
    source_copy = None
    staged = None
    published = False
    wrote_active = False
    registered_checkout = False
    try:
        try:
            os.rename(source, destination)
            published = True
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            holding = Path(tempfile.mkdtemp(prefix=".project-restore-", dir=source.parent))
            source_copy = holding / "project"
            os.rename(source, source_copy)
            staged = Path(tempfile.mkdtemp(prefix=".project-copy-", dir=destination.parent))
            shutil.copytree(source_copy, staged / "project", symlinks=True)
            if _snapshot_project_tree(staged / "project", action="restore") != (before_dirs, before_files):
                raise ValueError(f"Staged restore verification failed: {source}")
            if destination.exists() or destination.is_symlink():
                raise ValueError(f"Restore destination has become occupied: {destination}")
            os.rename(staged / "project", destination)
            published = True
            staged.rmdir()
            staged = None
        if _snapshot_project_tree(destination, action="restore") != (before_dirs, before_files):
            raise ValueError(f"Restore readback verification failed: {destination}")
        if source_copy is not None and _snapshot_project_tree(source_copy, action="restore") != (before_dirs, before_files):
            raise ValueError(f"Archived snapshot changed while being restored: {source}")
        if source.exists() or source.is_symlink():
            raise ValueError(f"Snapshot path was recreated during restore: {source}")
        if select:
            if marker.is_symlink():
                raise ValueError(f"Refusing to write through a symlink: {marker}")
            prior_marker_bytes = marker.read_bytes() if marker.exists() else None
            wrote_active = True
            write_verified_text(marker, slug + "\n", overwrite=True)
        if resolved_checkout is not None:
            reverified_checkout = _verify_checkout_dir(checkout)
            if reverified_checkout != resolved_checkout:
                raise ValueError(f"Checkout target changed during restore: {checkout}")
            prior_checkout = _aw._write_checkout_entry(root, slug, reverified_checkout)
            registered_checkout = True
        active_count = _validate_workspace(root)
    except BaseException:
        if registered_checkout:
            try:
                if prior_checkout is None:
                    _aw.remove_checkout(root, slug)
                else:
                    _aw._write_checkout_entry(root, slug, prior_checkout)
            except BaseException:
                pass
        if wrote_active:
            if prior_marker_bytes is None:
                if not marker.is_symlink():
                    marker.unlink(missing_ok=True)
            elif not marker.is_symlink() and not marker.parent.is_symlink():
                with tempfile.NamedTemporaryFile(dir=marker.parent, delete=False) as tmp_marker:
                    temp_marker_path = Path(tmp_marker.name)
                    tmp_marker.write(prior_marker_bytes)
                try:
                    if not marker.is_symlink():
                        temp_marker_path.replace(marker)
                finally:
                    temp_marker_path.unlink(missing_ok=True)
        previous = source_copy if source_copy is not None else destination
        if (published or source_copy is not None) and previous.exists() and not source.exists() and not source.is_symlink():
            os.rename(previous, source)
            if published and previous != destination:
                try:
                    matches_snapshot = _snapshot_project_tree(destination, action="restore") == (before_dirs, before_files)
                except (OSError, ValueError):
                    matches_snapshot = False
                if matches_snapshot:
                    deploy._remove_retired_backup(destination)
        if holding is not None and holding.exists() and not any(holding.iterdir()):
            holding.rmdir()
        raise
    finally:
        if staged is not None:
            deploy._remove_retired_backup(staged)
    if holding is not None:
        deploy._remove_retired_backup(holding)

    return {
        "project": slug,
        "snapshot": source.name,
        "date": snap_date,
        "dryRun": False,
        "restored": True,
        "source": str(source),
        "destination": str(destination),
        "fileCount": len(before_files),
        "directoryCount": len(before_dirs),
        "repository": expected_repo,
        "selectedActiveProject": wrote_active,
        "checkoutRegistered": registered_checkout,
        "checkoutPath": str(resolved_checkout) if resolved_checkout is not None else None,
        "activeProjectCount": active_count,
    }
