#!/usr/bin/env python3
"""Create and check a local, file-based workspace for AI-assisted projects."""

from contextlib import contextmanager
import tempfile
import argparse
import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import unicodedata

import aiwa_eval
import deploy
import integrations
import markdown_docs
import release_dist
import status_cards
import skills_bundle
import workspace_ops

VERSION = "1.1.0"
PROJECT_SCHEMA_VERSION = 1
CHECKOUTS_SCHEMA_VERSION = 1


def _resolve_templates_dir():
    base = Path(__file__).resolve().parent
    packaged = base / "aiwa_templates"
    if packaged.is_dir():
        return packaged
    return base / "templates"


TEMPLATES = _resolve_templates_dir()
DIRECTORIES = ("00 Inbox", "10 Projects", "20 Library", "30 Templates", "90 Archive", "99 System")
PROJECT_FILES = ("PROJECT.md", "TASKS.md", "HANDOFF.md")
GITHUB_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", re.ASCII)
OWNER_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", re.ASCII)
SLUG = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", re.ASCII)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
VOICE_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{2,79}", re.ASCII)
HANDOFF_KEYS = markdown_docs.HANDOFF_KEYS
_parse_handoff_text = markdown_docs.parse_handoff_text
_split_markdown_table_row = markdown_docs.split_markdown_table_row
_is_table_delimiter_row = markdown_docs.is_table_delimiter_row
_is_task_table_header = markdown_docs.is_task_table_header
_iter_markdown_tables_with_spans = markdown_docs.iter_markdown_tables_with_spans
_iter_markdown_tables = markdown_docs.iter_markdown_tables
_escape_markdown_table_cell = markdown_docs.escape_markdown_table_cell
_insert_task_table_row = markdown_docs.insert_task_table_row
_format_task_row = markdown_docs.format_task_row
_is_placeholder_task_row = markdown_docs.is_placeholder_task_row
_iter_task_rows_with_lines = markdown_docs.iter_task_rows_with_lines
_validate_single_line_text = markdown_docs.validate_single_line_text
_validate_multiline_body = markdown_docs.validate_multiline_body
_extract_project_goal = markdown_docs.extract_project_goal


def template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def require_directory(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"Expected a real directory: {path}")


def require_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")


def write_verified_text(path, content, overwrite=False, *, newline=None):
    if path.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {path}")
    require_directory(path.parent)
    if overwrite:
        if path.exists() and not path.is_file():
            raise ValueError(f"Expected a regular file: {path}")
        with path.open("w", encoding="utf-8", newline=newline) as handle:
            handle.write(content)
    else:
        with path.open("x", encoding="utf-8", newline=newline) as handle:
            handle.write(content)
    if path.is_symlink():
        raise ValueError(f"Readback verification failed: {path}")
    with path.open(encoding="utf-8", newline=newline) as handle:
        verified = handle.read() == content
    if not verified:
        raise ValueError(f"Readback verification failed: {path}")


def write_idempotent_output(path, content):
    if path.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {path}")
    require_directory(path.parent)
    if path.exists():
        require_file(path)
        with path.open(encoding="utf-8", newline="") as handle:
            if handle.read() == content:
                return False
    write_verified_text(path, content, overwrite=True, newline="")
    return True


def validate_iso_date(value):
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise ValueError("Use an ISO date formatted as YYYY-MM-DD.")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a valid calendar date formatted as YYYY-MM-DD.") from None
    return value


def ensure_claude_md(root):
    claude_file = root / "CLAUDE.md"
    if claude_file.is_symlink():
        raise ValueError(f"Expected a regular file: {claude_file}")
    if not claude_file.exists():
        write_verified_text(claude_file, template("CLAUDE.md"))


def init(root, claude_md=False):
    agent_rules = template("AGENTS.md")
    claude_rules = template("CLAUDE.md") if claude_md else None
    if root.is_symlink():
        raise ValueError(f"Workspace root cannot be a symlink: {root}")
    root.mkdir(exist_ok=True)
    if any(root.iterdir()):
        raise ValueError(f"Workspace root must be empty: {root}")
    for name in DIRECTORIES:
        (root / name).mkdir()
    write_verified_text(root / "AGENTS.md", agent_rules)
    if claude_rules is not None:
        write_verified_text(root / "CLAUDE.md", claude_rules)
    print(f"Workspace created: {root}")


def project_slug(slug):
    if len(slug) > 63 or not SLUG.fullmatch(slug):
        raise ValueError("Use a project slug such as podcast-site, up to 63 characters.")
    return slug


def github_url(value):
    if not GITHUB_URL.fullmatch(value) or value.rsplit("/", 1)[1] in (".", "..", ".git"):
        raise ValueError("Use a GitHub HTTPS repository URL without credentials, query, or fragment.")
    return value


def owner_repo_slug(value):
    if not OWNER_REPO.fullmatch(value):
        raise ValueError("Use owner/repository without credentials, query, or fragment.")
    github_url("https://github.com/" + value)
    return value


def validate_inbox_config(data, context="inbox configuration"):
    if not isinstance(data, dict):
        raise ValueError(f"Invalid {context}.")
    repo = data.get("repository")
    sender = data.get("sender")
    receiver = data.get("receiver")
    receiver_login = data.get("receiverLogin")
    base_branch = data.get("baseBranch")
    effective_receiver_login = integrations._validate_inbox_params(
        repo, sender, receiver, base_branch=base_branch, receiver_login=receiver_login
    )
    return {
        "repository": repo,
        "sender": sender,
        "receiver": receiver,
        "receiverLogin": effective_receiver_login,
        "baseBranch": base_branch,
    }


def format_project_config(slug, github=None, inbox=None, existing=None):
    payload = {
        **(existing or {}),
        "schemaVersion": PROJECT_SCHEMA_VERSION,
        "slug": slug,
        "repository": github,
    }
    if inbox is not None:
        payload["inbox"] = validate_inbox_config(inbox)
    else:
        payload.pop("inbox", None)
    return json.dumps(payload, indent=2) + "\n"


def read_project_config(project, expected_slug=None):
    config_file = project / "project.json"
    require_file(config_file)
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"Invalid JSON in project configuration: {config_file}") from None
    if not isinstance(data, dict) or data.get("schemaVersion") != PROJECT_SCHEMA_VERSION:
        raise ValueError(f"Unsupported project configuration schema: {config_file}")
    target_slug = project.name if expected_slug is None else expected_slug
    if data.get("slug") != target_slug:
        raise ValueError(f"Project configuration slug mismatch in {config_file}")
    repo = data.setdefault("repository", None)
    if repo is not None:
        if not isinstance(repo, str):
            raise ValueError(f"Invalid repository value in {config_file}")
        github_url(repo)
    if "inbox" in data and data["inbox"] is not None:
        data["inbox"] = validate_inbox_config(data["inbox"], f"inbox configuration in {config_file}")
    else:
        data.setdefault("inbox", None)
    return data


def projects_directory(root):
    require_directory(root)
    require_file(root / "AGENTS.md")
    projects = root / "10 Projects"
    require_directory(projects)
    return projects


def iter_project_dirs(root):
    for project in sorted((root / "10 Projects").iterdir()):
        if project.name.startswith(".") and not project.is_dir() and not project.is_symlink():
            continue
        require_directory(project)
        project_slug(project.name)
        yield project


def new_project(root, slug, github=None):
    project_slug(slug)
    projects = projects_directory(root)
    if github is not None:
        github_url(github)
    texts = {name: template(name).replace("{{project}}", slug) for name in PROJECT_FILES}
    texts["project.json"] = format_project_config(slug, github)
    if github:
        texts["REPOSITORY"] = github + "\n"
        texts["PROJECT.md"] += "\n## Code repository\n\n" + github + "\n"
    project = projects / slug
    project.mkdir()
    for name, value in texts.items():
        write_verified_text(project / name, value)
    print(f"Project created: {project}")


def project_repository(project, expected_slug=None):
    link = project / "REPOSITORY"
    config = project / "project.json"
    link_url = None
    if link.exists() or link.is_symlink():
        require_file(link)
        link_url = github_url(link.read_text(encoding="utf-8").strip())
    config_url = None
    has_config = config.exists() or config.is_symlink()
    if has_config:
        config_url = read_project_config(project, expected_slug=expected_slug)["repository"]
    if link_url is not None and has_config and config_url != link_url:
        raise ValueError(f"Repository mismatch between REPOSITORY and project.json in {project}")
    return link_url if link_url is not None else config_url


def repository_url(project):
    url = project_repository(project)
    if url is None:
        require_file(project / "REPOSITORY")
    return url


def _checkout_registry_location():
    explicit = os.environ.get("AIWORKSPACE_STATE_HOME", "").strip()
    if explicit:
        return Path(explicit).expanduser() / "checkouts.json", True
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "aiwa" / "checkouts.json", False
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "aiwa" / "checkouts.json", False
    return Path.home() / ".config" / "aiwa" / "checkouts.json", False


def _checkout_key(root, slug):
    return f"{root.resolve()}::{slug}"


def _read_checkout_registry(strict=False):
    reg_path, explicit = _checkout_registry_location()
    must_succeed = strict or explicit
    try:
        if reg_path.is_symlink():
            raise ValueError(f"Checkout registry cannot be a symlink: {reg_path}")
        if not reg_path.exists():
            return {}
        require_file(reg_path)
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict)
                or data.get("schemaVersion") != CHECKOUTS_SCHEMA_VERSION
                or not isinstance(data.get("checkouts"), dict)):
            raise ValueError(f"Invalid checkout registry format: {reg_path}")
        return {str(k): str(v) for k, v in data["checkouts"].items() if isinstance(k, str) and isinstance(v, str)}
    except OSError:
        if must_succeed:
            raise
        return {}
    except ValueError:
        if must_succeed:
            raise
        return {}


@contextmanager
def checkout_registry_lock(path):
    lock_path = path.with_suffix(".lock")
    if lock_path.is_symlink():
        raise ValueError(f"Invalid checkout registry lock: {lock_path}")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _check_no_symlink_ancestors(path, message="Selected path must not pass through a symlink."):
    candidate = Path(path)
    raw = candidate if candidate.is_absolute() else (Path.cwd() / candidate)
    if any(parent.is_symlink() for parent in (candidate, *candidate.absolute().parents)):
        raise ValueError(message)
    if raw.parts:
        accum = Path(raw.parts[0])
        if accum.is_symlink():
            raise ValueError(message)
        for part in raw.parts[1:]:
            accum = accum / part
            if accum.is_symlink():
                raise ValueError(message)


def _validate_checkout_registry_target(root):
    reg_path, _ = _checkout_registry_location()
    _check_no_symlink_ancestors(reg_path, f"Checkout registry cannot use a symlink: {reg_path}")
    if reg_path.with_suffix(".lock").is_symlink():
        raise ValueError(f"Invalid checkout registry lock: {reg_path.with_suffix('.lock')}")
    ancestor = reg_path.parent
    while not ancestor.exists() and not ancestor.is_symlink() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if ancestor.is_symlink() or not ancestor.is_dir():
        raise ValueError(f"Expected a real directory: {ancestor}")
    if reg_path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep local state outside the synced workspace.")
    return reg_path


def _write_checkout_entry(root, slug, destination):
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep Git clones outside the synced workspace.")
    reg_path = _validate_checkout_registry_target(root)
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    require_directory(reg_path.parent)
    with checkout_registry_lock(reg_path):
        entries = _read_checkout_registry(strict=True)
        key = _checkout_key(root, slug)
        prior_raw = entries.get(key)
        entries[key] = str(destination.resolve())
        payload = json.dumps({
            "schemaVersion": CHECKOUTS_SCHEMA_VERSION,
            "checkouts": dict(sorted(entries.items())),
        }, indent=2) + "\n"
        with tempfile.NamedTemporaryFile(dir=reg_path.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            write_verified_text(temp_path, payload, overwrite=True)
            temp_path.replace(reg_path)
        finally:
            temp_path.unlink(missing_ok=True)
    return Path(prior_raw) if prior_raw else None


def record_checkout(root, slug, destination):
    _, explicit = _checkout_registry_location()
    try:
        _write_checkout_entry(root, slug, destination)
    except OSError:
        if explicit:
            raise


def lookup_checkout(root, slug):
    entries = _read_checkout_registry(strict=False)
    raw = entries.get(_checkout_key(root, slug))
    return Path(raw) if raw else None


def remove_checkout(root, slug):
    reg_path, _ = _checkout_registry_location()
    if reg_path.is_symlink() or reg_path.parent.is_symlink():
        raise ValueError(f"Checkout registry cannot use a symlink: {reg_path}")
    if not reg_path.exists():
        return False
    if reg_path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep local state outside the synced workspace.")
    require_directory(reg_path.parent)
    with checkout_registry_lock(reg_path):
        entries = _read_checkout_registry(strict=True)
        key = _checkout_key(root, slug)
        if key not in entries:
            return False
        del entries[key]
        payload = json.dumps({
            "schemaVersion": CHECKOUTS_SCHEMA_VERSION,
            "checkouts": dict(sorted(entries.items())),
        }, indent=2) + "\n"
        with tempfile.NamedTemporaryFile(dir=reg_path.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            write_verified_text(temp_path, payload, overwrite=True)
            temp_path.replace(reg_path)
        finally:
            temp_path.unlink(missing_ok=True)
        return True


def is_valid_checkout(destination, expected_github=None):
    if destination.is_symlink() or not destination.is_dir() or not shutil.which("git"):
        return False
    checkout = subprocess.run(
        ["git", "-C", str(destination), "rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}"],
        capture_output=True, text=True,
    )
    checkout_info = checkout.stdout.splitlines()
    if checkout.returncode or len(checkout_info) != 2:
        return False
    if Path(checkout_info[0]).resolve() != destination.resolve():
        return False
    if expected_github is not None:
        remote = subprocess.run(
            ["git", "-C", str(destination), "config", "--local", "--get-all", "remote.origin.url"],
            capture_output=True, text=True,
        )
        if remote.returncode or remote.stdout.splitlines() != [expected_github]:
            return False
    return True


def clone_project(root, slug, destination):
    project = projects_directory(root) / project_slug(slug)
    require_directory(project)
    url = repository_url(project)
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Clone destination must be new: {destination}")
    require_directory(destination.parent)
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep Git clones outside the synced workspace.")
    subprocess.run(["git", "clone", "--", url, str(destination)], check=True)
    record_checkout(root, slug, destination)
    print(f"Repository cloned: {destination}")


def active_project(root):
    marker = root / "99 System" / "ACTIVE_PROJECT"
    if not marker.exists() and not marker.is_symlink():
        return None
    require_file(marker)
    slug = project_slug(marker.read_text(encoding="utf-8").strip())
    target = root / "10 Projects" / slug
    if not target.exists():
        raise ValueError(f"Active project does not exist: {slug}")
    require_directory(target)
    return slug


def _validate_workspace_layout(root):
    require_directory(root)
    require_file(root / "AGENTS.md")
    claude_file = root / "CLAUDE.md"
    if claude_file.exists() or claude_file.is_symlink():
        require_file(claude_file)
    for name in DIRECTORIES:
        require_directory(root / name)


def _validate_workspace(root):
    _validate_workspace_layout(root)
    count = 0
    for project in iter_project_dirs(root):
        for name in PROJECT_FILES:
            require_file(project / name)
        project_repository(project)
        deploy.read_deploy_record(project)
        count += 1
    active_project(root)
    return count


def check(root):
    count = _validate_workspace(root)
    print(f"Workspace layout is valid ({count} project(s)).")


def select_project(root, slug):
    project_slug(slug)
    _validate_workspace(root)
    target = root / "10 Projects" / slug
    if not target.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(target)
    write_verified_text(root / "99 System" / "ACTIVE_PROJECT", slug + "\n", overwrite=True)
    print(f"Active project set: {slug}")


def checkout_path(root, slug):
    project = projects_directory(root) / project_slug(slug)
    require_directory(project)
    recorded = lookup_checkout(root, slug)
    if recorded is None:
        raise ValueError(f"No local checkout recorded for project: {slug}")
    expected_repo = project_repository(project)
    if not is_valid_checkout(recorded, expected_repo):
        raise ValueError(f"Recorded checkout is missing or failed Git verification: {recorded}")
    print(recorded)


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
        removed_checkout = remove_checkout(root, slug)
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
            prior_checkout = _write_checkout_entry(root, slug, reverified_checkout)
            registered_checkout = True
        active_count = _validate_workspace(root)
    except BaseException:
        if registered_checkout:
            try:
                if prior_checkout is None:
                    remove_checkout(root, slug)
                else:
                    _write_checkout_entry(root, slug, prior_checkout)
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


def setup(root, slug, github=None, destination=None, claude_md=False):
    project_slug(slug)
    if github is not None:
        github_url(github)
    require_directory(root.parent)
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
                raise ValueError("Existing checkout must be a Git root with a commit and the expected origin.")
            existing_checkout = True
    if not root.is_symlink() and (not root.exists() or (root.is_dir() and not any(root.iterdir()))):
        init(root, claude_md=claude_md)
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
    if destination is not None:
        if existing_checkout:
            record_checkout(root, slug, destination)
            print(f"Existing checkout verified: {destination}")
        else:
            clone_project(root, slug, destination)
    check(root)


def collect_repository_targets(root=None, explicit_repos=None):
    mapping = {}
    if root is not None:
        _validate_workspace(root)
        for project in iter_project_dirs(root):
            url = project_repository(project)
            if url is not None:
                repo = url[len("https://github.com/"):]
                mapping.setdefault(repo, []).append(project.name)
    for raw in explicit_repos or ():
        repo = owner_repo_slug(raw)
        mapping.setdefault(repo, [])
    if not mapping:
        raise ValueError("No linked GitHub repositories found. Pass a workspace with linked projects or --repo.")
    return mapping


def workspace_summary(root, *, selected_slugs=None):
    if selected_slugs is None:
        _validate_workspace(root)
        selected = active_project(root)
        project_dirs = list(iter_project_dirs(root))
    else:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        marker = root / "99 System" / "ACTIVE_PROJECT"
        selected = None
        if marker.exists() or marker.is_symlink():
            require_file(marker)
            candidate_slug = project_slug(marker.read_text(encoding="utf-8").strip())
            if candidate_slug in selected_slugs:
                selected = candidate_slug
        project_dirs = []
        for slug in sorted(selected_slugs):
            project_slug(slug)
            proj_dir = root / "10 Projects" / slug
            workspace_ops._check_path_ancestors(proj_dir)
            require_directory(proj_dir)
            for name in PROJECT_FILES:
                require_file(proj_dir / name)
            project_repository(proj_dir)
            deploy.read_deploy_record(proj_dir)
            project_dirs.append(proj_dir)
    projects_data = []
    totals = {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0}
    for project in project_dirs:
        tasks, counts = parse_tasks(project / "TASKS.md")
        for key in totals:
            totals[key] += counts[key]
        handoff = parse_handoff(project / "HANDOFF.md")
        repo_url = project_repository(project)
        if selected_slugs is not None:
            checkout_info = {"status": "not_checked", "path": None}
        else:
            recorded = lookup_checkout(root, project.name)
            if recorded is None:
                checkout_info = {"status": "unregistered", "path": None}
            elif is_valid_checkout(recorded, repo_url):
                checkout_info = {"status": "verified", "path": str(recorded)}
            else:
                checkout_info = {"status": "invalid", "path": str(recorded)}
        projects_data.append({
            "slug": project.name,
            "active": project.name == selected,
            "repository": repo_url,
            "checkout": checkout_info,
            "deploy": _summarize_deploy_status(project, inspect_local=selected_slugs is None),
            "taskCounts": counts,
            "openTasks": [item for item in tasks if item["status"].lower() != "done"],
            "handoff": handoff,
        })
    return {
        "workspace": str(root),
        "activeProject": selected,
        "projectCount": len(projects_data),
        "taskTotals": totals,
        "projects": projects_data,
    }


def format_inbox_text(data):
    lines = [
        f"Handoff inbox ({data['repository']} -> {data['receiver']}): "
        f"pending={data['pendingCount']} acknowledged={data['acknowledgedCount']} completed={data['completedCount']}"
    ]
    if not data["handoffs"]:
        lines.append("- None.")
    for item in data["handoffs"]:
        lines.append(
            f"- PR #{item['number']} [{item['status']}] ({item['headSha']}): {item['title']} ({item['url']})"
        )
        for receipt in item["unverifiedResultComments"]:
            lines.append(f"  Unverified RESULT {receipt['resultCommitSha']}: {receipt['error']}")
    return "\n".join(lines)


def format_handoff_lookup_text(data):
    lines = [
        f"Handoff PR #{data['number']} ({data['repository']} -> {data['receiver']}): {data['status']}",
        f"- Expected head: {data['expectedHeadSha']}",
        f"- Current head: {data['currentHeadSha']}",
        f"- PR URL: {data['url']}",
    ]
    if data["status"] == "verified_result":
        lines.append(f"- Result commit: {data['resultCommitSha']} ({data['resultCommitUrl']})")
        if data["resultCommentUrl"]:
            lines.append(f"- Result receipt: {data['resultCommentUrl']}")
    elif data["status"] == "unavailable_result":
        for receipt in data["unverifiedResultComments"]:
            lines.append(f"- Unverified result {receipt['resultCommitSha']}: {receipt['error']}")
    elif data["status"] == "acknowledged":
        lines.append(f"- ACK receipts: {len(data['ackComments'])}")
    return "\n".join(lines)


def resolve_inbox_settings(
    repo=None,
    workspace=None,
    project_slug_arg=None,
    sender=None,
    receiver=None,
    receiver_login=None,
    base_branch=None,
):
    saved = None
    linked_repo = None
    if workspace is not None:
        slug = resolve_target_project(workspace, project_slug_arg)
        project = workspace / "10 Projects" / slug
        if (project / "project.json").exists():
            saved = read_project_config(project).get("inbox")
        url = project_repository(project)
        if url is not None:
            linked_repo = url[len("https://github.com/"):]
    elif project_slug_arg is not None:
        raise ValueError("--project requires --workspace.")

    if repo is not None:
        target_repo = owner_repo_slug(repo)
    elif saved is not None:
        target_repo = saved["repository"]
    elif linked_repo is not None:
        target_repo = linked_repo
    else:
        raise ValueError("Pass --repo owner/repository or --workspace <root> with a linked or configured project.")

    final_sender = sender if sender is not None else (saved["sender"] if saved else None)
    final_receiver = receiver if receiver is not None else (saved["receiver"] if saved else None)
    if final_sender is None or final_receiver is None:
        raise ValueError(
            "Pass --sender and --receiver, or configure a project inbox first with 'inbox-config'."
        )
    if receiver_login is not None:
        final_receiver_login = receiver_login
    elif saved is not None and final_sender == saved["sender"]:
        final_receiver_login = saved["receiverLogin"]
    else:
        final_receiver_login = final_sender
    final_base = base_branch if base_branch is not None else (saved["baseBranch"] if saved else "main")
    return {
        "repository": target_repo,
        "sender": final_sender,
        "receiver": final_receiver,
        "receiverLogin": final_receiver_login,
        "baseBranch": final_base,
    }


def configure_project_inbox(
    root,
    slug=None,
    repo=None,
    sender=None,
    receiver=None,
    receiver_login=None,
    base_branch=None,
    dry_run=False,
    disable=False,
    show=False,
):
    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    config_file = project / "project.json"
    existing_repo_url = project_repository(project)
    existing_cfg = read_project_config(project) if config_file.exists() else None
    before_inbox = existing_cfg.get("inbox") if existing_cfg is not None else None

    if show:
        return {
            "project": target_slug,
            "configFile": str(config_file),
            "configured": before_inbox is not None,
            "inbox": before_inbox,
            "dryRun": False,
            "updated": False,
            "changes": [],
        }

    if disable:
        after_inbox = None
    else:
        linked_repo = existing_repo_url[len("https://github.com/"):] if existing_repo_url else None
        chosen_repo = (
            owner_repo_slug(repo)
            if repo is not None
            else (before_inbox["repository"] if before_inbox else linked_repo)
        )
        if chosen_repo is None:
            raise ValueError("Pass --repo owner/repository or link a GitHub repository to the project first.")
        chosen_sender = sender if sender is not None else (before_inbox["sender"] if before_inbox else None)
        chosen_receiver = receiver if receiver is not None else (before_inbox["receiver"] if before_inbox else None)
        if chosen_sender is None or chosen_receiver is None:
            raise ValueError("Configuring a project inbox requires --sender and --receiver.")
        if receiver_login is not None:
            chosen_receiver_login = receiver_login
        elif before_inbox is not None and chosen_sender == before_inbox["sender"]:
            chosen_receiver_login = before_inbox["receiverLogin"]
        else:
            chosen_receiver_login = chosen_sender
        chosen_base = base_branch if base_branch is not None else (before_inbox["baseBranch"] if before_inbox else "main")
        after_inbox = validate_inbox_config({
            "repository": chosen_repo,
            "sender": chosen_sender,
            "receiver": chosen_receiver,
            "receiverLogin": chosen_receiver_login,
            "baseBranch": chosen_base,
        })

    changes = []
    if before_inbox != after_inbox:
        for key in ("repository", "sender", "receiver", "receiverLogin", "baseBranch"):
            old_val = before_inbox.get(key) if before_inbox else None
            new_val = after_inbox.get(key) if after_inbox else None
            if old_val != new_val:
                changes.append({"field": key, "before": old_val, "after": new_val})

    if dry_run or not changes:
        return {
            "project": target_slug,
            "configFile": str(config_file),
            "configured": after_inbox is not None,
            "before": before_inbox,
            "after": after_inbox,
            "inbox": after_inbox if not dry_run else before_inbox,
            "dryRun": dry_run,
            "updated": False,
            "changes": changes,
        }

    write_verified_text(
        config_file,
        format_project_config(target_slug, existing_repo_url, inbox=after_inbox, existing=existing_cfg),
        overwrite=True,
    )
    _validate_workspace(root)
    return {
        "project": target_slug,
        "configFile": str(config_file),
        "configured": after_inbox is not None,
        "before": before_inbox,
        "after": after_inbox,
        "inbox": after_inbox,
        "dryRun": False,
        "updated": True,
        "changes": changes,
    }


def resolve_inbox_repository(repo=None, workspace=None, project_slug_arg=None):
    if repo is not None and workspace is not None:
        raise ValueError("Pass either --repo or --workspace, not both.")
    if repo is not None:
        return owner_repo_slug(repo)
    if workspace is None:
        raise ValueError("Pass --repo owner/repository or --workspace <root> [--project <slug>].")
    _validate_workspace(workspace)
    slug = project_slug(project_slug_arg) if project_slug_arg is not None else active_project(workspace)
    if slug is None:
        raise ValueError("--workspace requires --project or an active project in 99 System/ACTIVE_PROJECT.")
    project = workspace / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    url = repository_url(project)
    return url[len("https://github.com/"):]


def format_summary_text(data):
    lines = [f"Workspace summary ({data['projectCount']} project(s))"]
    if data["activeProject"]:
        lines.append(f"Active project: {data['activeProject']}")
    for proj in data["projects"]:
        marker = " [active]" if proj["active"] else ""
        counts = proj["taskCounts"]
        last = proj["handoff"]["Last verified result"] or "pending"
        next_step = proj["handoff"]["Next action"] or "none"
        deploy_info = proj.get("deploy")
        deploy_suffix = ""
        if deploy_info and deploy_info.get("configured"):
            preview = deploy_info.get("preview")
            prod = deploy_info.get("production")
            if deploy_info.get("pendingHandoff"):
                deploy_suffix = f" | deploy=recovery-pending({deploy_info['pendingHandoff']})"
            elif (preview and preview["localStatus"] in ("drifted", "invalid")) or (
                prod and prod["localStatus"] in ("drifted", "invalid")
            ):
                deploy_suffix = " | deploy=drifted"
            elif prod is not None and deploy_info.get("inSync"):
                deploy_suffix = f" | deploy=prod:{prod['buildDigest'][:12]}"
            elif prod is not None and deploy_info["recordedDigestsMatch"]:
                deploy_suffix = f" | deploy=recorded-prod:{prod['buildDigest'][:12]}"
            elif prod is not None and preview is not None:
                deploy_suffix = f" | deploy=preview:{preview['buildDigest'][:12]}->prod:{prod['buildDigest'][:12]}"
            elif preview is not None:
                deploy_suffix = f" | deploy=preview-only:{preview['buildDigest'][:12]}"
        lines.append(
            f"- {proj['slug']}{marker}: open={counts['open']} in_progress={counts['in_progress']} "
            f"in_review={counts['in_review']} done={counts['done']} | last={last} | next={next_step}{deploy_suffix}"
        )
    return "\n".join(lines)


def resolve_target_project(root, slug=None):
    _validate_workspace(root)
    return _select_target_project(root, slug)


def _select_target_project(root, slug):
    if slug is not None:
        project_slug(slug)
        target = root / "10 Projects" / slug
        if not target.exists():
            raise ValueError(f"Project does not exist: {slug}")
        require_directory(target)
        return slug
    selected = active_project(root)
    if selected is not None:
        return selected
    project_names = [project.name for project in iter_project_dirs(root)]
    if len(project_names) == 1:
        return project_names[0]
    if not project_names:
        raise ValueError("Workspace has no projects yet. Create one with 'new' or 'setup'.")
    raise ValueError(
        f"Multiple projects exist ({', '.join(project_names)}). "
        "Pass a project slug or run 'select <workspace> <slug>'."
    )


def project_status_card(root, slug=None):
    _validate_workspace_layout(root)
    target_slug = _select_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    for filename in PROJECT_FILES:
        require_file(project / filename)
    project_text = (project / "PROJECT.md").read_text(encoding="utf-8")
    tasks, counts = parse_tasks(project / "TASKS.md")
    handoff = parse_handoff(project / "HANDOFF.md")
    repo_url = project_repository(project)
    card = status_cards.build_status_card(
        target_slug,
        _extract_project_goal(project_text),
        project_text,
        tasks,
        counts,
        handoff,
        repository_url=repo_url,
    )
    return card, status_cards.render_status_card_markdown(card)


def project_status_index(root, slugs, observed_date=None, stale_days=status_cards.DEFAULT_STALE_DAYS, card_base_url=None):
    if not slugs:
        raise ValueError("Specify at least one project slug with --project.")
    observed = validate_iso_date(observed_date) if observed_date is not None else datetime.date.today().isoformat()
    ordered_slugs = []
    seen = set()
    for raw_slug in slugs:
        slug = project_slug(raw_slug)
        if slug not in seen:
            seen.add(slug)
            ordered_slugs.append(slug)
    cards = []
    for slug in ordered_slugs:
        card, _ = project_status_card(root, slug)
        cards.append(card)
    index_data = status_cards.build_status_index(
        cards,
        observed_date_str=observed,
        stale_days=stale_days,
        card_base_url=card_base_url,
    )
    return index_data, status_cards.render_status_index_markdown(index_data)


def start_session(root, slug=None):
    target_slug = resolve_target_project(root, slug)
    selected = active_project(root)
    project = root / "10 Projects" / target_slug
    project_text = (project / "PROJECT.md").read_text(encoding="utf-8")
    tasks, counts = parse_tasks(project / "TASKS.md")
    handoff = parse_handoff(project / "HANDOFF.md")
    repo_url = project_repository(project)
    recorded = lookup_checkout(root, target_slug)
    if recorded is None:
        checkout_info = {"status": "unregistered", "path": None}
    elif is_valid_checkout(recorded, repo_url):
        checkout_info = {"status": "verified", "path": str(recorded)}
    else:
        checkout_info = {"status": "invalid", "path": str(recorded)}
    return {
        "workspace": str(root),
        "project": target_slug,
        "active": target_slug == selected,
        "goal": _extract_project_goal(project_text),
        "repository": repo_url,
        "checkout": checkout_info,
        "taskCounts": counts,
        "openTasks": [item for item in tasks if item["status"].lower() != "done"],
        "handoff": handoff,
        "files": {
            "project": str(project / "PROJECT.md"),
            "tasks": str(project / "TASKS.md"),
            "handoff": str(project / "HANDOFF.md"),
        },
    }


def format_start_text(data):
    marker = " [active]" if data["active"] else ""
    lines = [f"Project: {data['project']}{marker}"]
    if data["goal"]:
        lines.append(f"Goal: {data['goal'].splitlines()[0]}")
    if data["repository"]:
        lines.append(f"Repository: {data['repository']} (checkout: {data['checkout']['status']})")
    handoff = data["handoff"]
    lines.append(f"Last verified result: {handoff['Last verified result'] or 'pending'}")
    if handoff["Evidence"]:
        lines.append(f"Evidence: {handoff['Evidence']}")
    if handoff["Open questions or blockers"]:
        lines.append(f"Blockers: {handoff['Open questions or blockers']}")
    lines.append(f"Next action: {handoff['Next action'] or 'none'}")
    counts = data["taskCounts"]
    lines.append(
        f"Tasks: open={counts['open']} in_progress={counts['in_progress']} "
        f"in_review={counts['in_review']} done={counts['done']}"
    )
    for item in data["openTasks"]:
        lines.append(f"- [{item['status']}] {item['task']} -> {item['nextAction']}")
    return "\n".join(lines)


def create_note(root, slug, title, body, project=None, date_str=None):
    project_slug(slug)
    clean_title = _validate_single_line_text(title, "--title")
    clean_body = _validate_multiline_body(body, "--body")
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace(root)
    if project is not None:
        project_slug(project)
        project_dir = root / "10 Projects" / project
        if not project_dir.exists():
            raise ValueError(f"Project does not exist: {project}")
        require_directory(project_dir)

    meta_lines = [f"- Date: {chosen_date}"]
    if project is not None:
        meta_lines.append(f"- Project: {project}")
    content = f"# {clean_title}\n\n" + "\n".join(meta_lines) + f"\n\n{clean_body}\n"

    target = root / "00 Inbox" / f"{chosen_date}-{slug}.md"
    if target.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {target}")
    if target.exists():
        require_file(target)
        if target.read_text(encoding="utf-8") == content:
            return {
                "path": str(target),
                "date": chosen_date,
                "slug": slug,
                "project": project,
                "updated": False,
            }
        raise ValueError(f"Inbox note already exists with different content: {target}")
    write_verified_text(target, content)
    return {
        "path": str(target),
        "date": chosen_date,
        "slug": slug,
        "project": project,
        "updated": True,
    }


def list_notes(root, *, project=None, limit=None):
    _validate_workspace(root)
    if project is not None:
        project_slug(project)
    if limit is not None and limit < 1:
        raise ValueError("--limit must be a positive integer.")

    inbox_dir = root / "00 Inbox"
    if not inbox_dir.is_dir():
        return {"workspace": str(root), "total": 0, "count": 0, "notes": []}

    date_prefix_re = re.compile(r"^(\d{4}-\d{2}-\d{2})-")
    items = []
    for path in sorted(inbox_dir.iterdir()):
        if path.name.startswith(".") or path.suffix.lower() != ".md":
            continue
        if path.is_symlink():
            continue
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        title = None
        note_date = None
        note_project = None
        for line in text.splitlines():
            stripped = line.strip()
            if title is None and stripped.startswith("# "):
                title = stripped[2:].strip()
            elif note_date is None and stripped.startswith("- Date:"):
                candidate = stripped.split(":", 1)[1].strip()
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
                    note_date = candidate
            elif note_project is None and stripped.startswith("- Project:"):
                candidate = stripped.split(":", 1)[1].strip()
                if candidate:
                    note_project = candidate
        if note_date is None:
            match = date_prefix_re.match(path.name)
            if match:
                note_date = match.group(1)
        if project is not None and note_project != project:
            continue
        items.append({
            "file": path.name,
            "title": title or path.stem,
            "date": note_date,
            "project": note_project,
            "bytes": path.stat().st_size,
        })

    items.sort(key=lambda item: (item["date"] or "", item["file"]), reverse=True)
    total = len(items)
    if limit is not None:
        items = items[:limit]
    return {
        "workspace": str(root),
        "total": total,
        "count": len(items),
        "notes": items,
    }


def format_note_list_text(data):
    if not data["notes"]:
        return "No inbox notes found."
    header = f"Inbox notes ({data['count']} of {data['total']}):"
    lines = [header]
    for item in data["notes"]:
        date_part = item["date"] or "undated"
        project_part = f" [{item['project']}]" if item["project"] else ""
        lines.append(f"- {date_part} · {item['title']}{project_part} ({item['file']})")
    return "\n".join(lines)


def workspace_status(root):
    try:
        _validate_workspace(root)
    except (OSError, ValueError) as exc:
        return {
            "workspace": str(root),
            "version": VERSION,
            "checkOk": False,
            "checkMessage": str(exc),
            "activeProject": None,
            "projectCount": 0,
            "noteCount": 0,
            "taskTotals": {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0},
            "latestHandoff": None,
        }

    project_dirs = list(iter_project_dirs(root))
    selected = active_project(root)
    inbox_dir = root / "00 Inbox"
    note_count = 0
    if inbox_dir.is_dir():
        for path in inbox_dir.iterdir():
            if not path.name.startswith(".") and path.suffix.lower() == ".md" and not path.is_symlink() and path.is_file():
                note_count += 1

    totals = {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0}
    latest_handoff = None
    for project in project_dirs:
        _, counts = parse_tasks(project / "TASKS.md")
        for key in totals:
            totals[key] += counts[key]
        if project.name == selected:
            ho = parse_handoff(project / "HANDOFF.md")
            latest_handoff = {
                "project": project.name,
                "date": ho.get("Date") or None,
                "result": ho.get("Last verified result") or None,
            }

    return {
        "workspace": str(root),
        "version": VERSION,
        "checkOk": True,
        "checkMessage": f"Workspace layout is valid ({len(project_dirs)} project(s)).",
        "activeProject": selected,
        "projectCount": len(project_dirs),
        "noteCount": note_count,
        "taskTotals": totals,
        "latestHandoff": latest_handoff,
    }


def format_status_text(data):
    check_label = "ok" if data["checkOk"] else "failed"
    lines = [
        f"Workspace: {data['workspace']}",
        f"Version: {data['version']}",
        f"Check: {check_label} ({data['checkMessage']})",
    ]
    if data["checkOk"]:
        totals = data["taskTotals"]
        lines.append(f"Active project: {data['activeProject'] or 'none'}")
        lines.append(f"Projects: {data['projectCount']}")
        lines.append(f"Inbox notes: {data['noteCount']}")
        lines.append(
            f"Tasks: open={totals['open']} in_progress={totals['in_progress']} "
            f"in_review={totals['in_review']} done={totals['done']}"
        )
        if data["latestHandoff"]:
            ho = data["latestHandoff"]
            lines.append(f"Latest handoff ({ho['project']}): {ho['date'] or 'undated'} — {ho['result'] or 'none'}")
    return "\n".join(lines)


def run_demo(keep_dir=None):
    """Run a self-contained 10-second offline walkthrough of the AIWA Core handoff loop."""
    from contextlib import redirect_stdout
    import io

    if keep_dir is not None:
        ws = Path(keep_dir).expanduser()
        if ws.is_symlink():
            raise ValueError(f"Refusing to write demo workspace through a symlink: {ws}")
        if ws.exists():
            raise ValueError(f"Demo destination already exists (choose a new path): {ws}")
        if not ws.parent.exists():
            raise ValueError(f"Parent directory does not exist: {ws.parent}")
        workspace_ops._check_path_ancestors(ws.parent)
        kept = True
        tmp_ctx = None
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="aiwa-demo-")
        ws = Path(tmp_ctx.name) / "AIWorkspace-demo"
        kept = False

    try:
        with redirect_stdout(io.StringIO()):
            setup(ws, "demo")
            select_project(ws, "demo")
        task_res = task_add(
            ws,
            "demo",
            task="Draft cross-model API spec",
            owner="model-a",
            evidence="10 Projects/demo/PROJECT.md",
            next_action="Review spec and implement tests in Model B",
            status="in_progress",
        )
        note_res = create_note(
            ws,
            "kickoff",
            title="Kickoff decisions",
            body="Agreed to keep project state in plain Markdown + Git so any model can continue cleanly.",
            project="demo",
        )
        close_res = close_session(
            ws,
            "demo",
            result="API spec drafted and checked in Model A",
            evidence="10 Projects/demo/TASKS.md",
            next_action="Implement tests in Model B (Claude, Codex, Gemini, or local Ollama)",
            decision="Plain Markdown handoffs without vendor lock-in.",
        )
        start_res = start_session(ws, "demo")
        status_res = workspace_status(ws)
        notes_res = list_notes(ws)
        ho = start_res["handoff"]
        return {
            "ok": bool(status_res["checkOk"]),
            "kept": kept,
            "workspace": str(ws) if kept else None,
            "project": "demo",
            "steps": [
                {"step": "setup", "detail": "Initialized workspace and created project 'demo'"},
                {"step": "task-add", "detail": task_res["item"]["task"]},
                {"step": "note", "detail": Path(note_res["path"]).name},
                {"step": "close", "detail": ho["Last verified result"]},
                {"step": "start", "detail": ho["Next action"]},
                {"step": "status", "detail": status_res["checkMessage"]},
            ],
            "status": status_res,
            "noteCount": notes_res["count"],
            "handoff": ho,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def format_demo_text(data):
    lines = [
        "AIWA 10-Second Offline Demo (Model A -> HANDOFF.md -> Model B)",
        "",
        "1. Setup workspace & active project: demo",
        f"2. Recorded task: {data['steps'][1]['detail']}",
        f"3. Saved inbox note: 00 Inbox/{data['steps'][2]['detail']}",
        f"4. Model A closed session (aiwa close): {data['handoff']['Last verified result']}",
        f"5. Model B picked up exact state (aiwa start): Next action -> {data['handoff']['Next action']}",
        f"6. Workspace check (aiwa status): {data['status']['checkMessage']} ({data['noteCount']} inbox note)",
        "",
    ]
    if data["kept"] and data["workspace"]:
        lines.append(f"Demo workspace kept at: {data['workspace']}")
    else:
        lines.append("Temporary demo files cleaned up automatically (pass --keep DIR to inspect them).")
    lines.append("Next step: aiwa setup ~/AIWorkspace my-project")
    return "\n".join(lines)



# Register module under 'aiworkspace' even when executed as __main__
sys.modules.setdefault("aiworkspace", sys.modules[__name__])

from aiwa_deploy_ops import (  # noqa: E402
    _check_archive_dir_ready,
    _write_deploy_handoff,
    _deliver_deploy_stage,
    deploy_preview,
    deploy_promote,
    deploy_status,
)
from aiwa_session_ops import (  # noqa: E402
    record_handoff,
    _has_meaningful_handoff,
    handoff_log,
    format_handoff_log_text,
    task_list,
    format_task_list_text,
    task_add,
    task_update,
    close_session,
    _next_agents_backup_path,
    upgrade_workspace,
)
from aiwa_voice_reports import (  # noqa: E402
    _handoff_matches_voice_id,
    _scan_slug_voice_archive,
    _lookup_project_voice_handoff,
    voice_lookup,
    format_voice_lookup_text,
    voice_handoff,
    review_handoff,
    render_report_markdown,
    scheduled_report,
)
from aiwa_cli_main import (  # noqa: E402
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())
