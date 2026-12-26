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


def _check_archive_dir_ready(root, slug):
    archive_dir = root / "90 Archive" / slug
    if archive_dir.is_symlink() or (archive_dir.exists() and not archive_dir.is_dir()):
        raise ValueError(f"Expected a real directory: {archive_dir}")


def _write_deploy_handoff(root, slug, content, date_str_explicit):
    handoff_file = root / "10 Projects" / slug / "HANDOFF.md"
    require_file(handoff_file)
    existing_content = handoff_file.read_text(encoding="utf-8")
    existing_fields = _parse_handoff_text(existing_content)
    expected_fields = _parse_handoff_text(content)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_handoff = existing_content == content
    if not date_str_explicit and prior_valid_date is not None:
        same_handoff = existing_content == content.replace(
            f"- Date: {expected_fields['Date']}\n", f"- Date: {prior_valid_date}\n", 1
        )
    if same_handoff:
        return None, False
    has_meaningful_handoff = (
        bool(existing_fields["Last verified result"])
        or any(existing_fields[k] for k in HANDOFF_KEYS if k != "Date")
        or existing_content.strip() != template("HANDOFF.md").strip()
    )
    archived_path = None
    if has_meaningful_handoff:
        archived_path, _ = _write_handoff_archive(root, slug, existing_content, existing_fields)
    write_verified_text(handoff_file, content, overwrite=True)
    return archived_path, True


def _deliver_deploy_stage(root, slug, stage, record, existing_record, same_stage, handoff_content, explicit_date):
    project = root / "10 Projects" / slug
    record_file = project / "DEPLOY.json"
    handoff_file = project / "HANDOFF.md"
    if same_stage:
        record = dict(existing_record)
        pending = record.get("pendingHandoff")
        if pending is None or pending["stage"] != stage:
            return None, False
    else:
        # Persist the previous handoff fingerprint before delivering this milestone.
        pending = {
            "stage": stage,
            "previousHandoffDigest": hashlib.sha256(handoff_file.read_bytes()).hexdigest(),
        }
        record["pendingHandoff"] = pending
        write_verified_text(record_file, deploy.format_deploy_record(record), overwrite=True)

    archived = None
    if hashlib.sha256(handoff_file.read_bytes()).hexdigest() == pending["previousHandoffDigest"]:
        archived, _ = _write_deploy_handoff(root, slug, handoff_content, explicit_date)
    # A different handoff either completed delivery or superseded it.
    del record["pendingHandoff"]
    write_verified_text(record_file, deploy.format_deploy_record(record), overwrite=True)
    return archived, True


def deploy_preview(
    root,
    slug,
    source_dir,
    preview_dir=None,
    preview_url=None,
    verify_url=False,
    commit_sha=None,
    date_str=None,
):
    project_slug(slug)
    if preview_dir is None and preview_url is None:
        raise ValueError("Provide a preview target via --preview-dir or --preview-url with --verify-url.")
    if verify_url and preview_url is None:
        raise ValueError("--verify-url requires --preview-url.")
    if preview_dir is None and not verify_url:
        raise ValueError(
            "Cannot verify preview publication from a URL and local hash alone; "
            "pass --preview-dir for local verification or --verify-url to read back the published HTTPS site."
        )
    if preview_url is not None:
        deploy.validate_https_url(preview_url, label="preview URL")
    if commit_sha is not None:
        deploy.validate_commit_sha(commit_sha)
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    deploy.check_path_ancestors(root, "Workspace root must not pass through a symlink.")
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    require_file(project / "HANDOFF.md")
    _check_archive_dir_ready(root, slug)

    deploy.check_path_ancestors(
        source_dir,
        f"Static site source directory must not pass through a symlink: {source_dir}",
    )
    deploy.ensure_outside_workspace(root, source_dir, "source directory")
    resolved_preview_dir = None
    if preview_dir is not None:
        deploy.check_path_ancestors(
            preview_dir,
            f"Preview target directory must not pass through a symlink: {preview_dir}",
        )
        deploy.ensure_outside_workspace(root, preview_dir, "preview directory")
        resolved_preview_dir = str(preview_dir.resolve())

    manifest = deploy.build_manifest(source_dir)
    digest = manifest["buildDigest"]
    existing_record = deploy.read_deploy_record(project)

    if existing_record:
        pending_handoff = existing_record.get("pendingHandoff")
        if isinstance(pending_handoff, dict) and pending_handoff.get("stage") == "production":
            raise ValueError(
                "Preview staging blocked: interrupted production deploy handoff is pending recovery; "
                "rerun deploy-promote first."
            )
        prior_preview_dir = (existing_record.get("preview") or {}).get("targetDir")
        if prior_preview_dir:
            prior_preview_path = deploy.validate_recorded_target_dir(
                root, prior_preview_dir, "recorded preview directory"
            )
            if deploy.paths_overlap(source_dir, prior_preview_path):
                raise ValueError("Static site source directory must not overlap the recorded preview directory.")
            if (
                preview_dir is not None
                and prior_preview_path.resolve() != preview_dir.resolve()
                and deploy.paths_overlap(preview_dir, prior_preview_path)
            ):
                raise ValueError("Preview target directory must not overlap the previously recorded preview directory.")
        production_dir = (existing_record.get("production") or {}).get("targetDir")
        if production_dir:
            prod_target_path = deploy.validate_recorded_target_dir(
                root, production_dir, "recorded production directory"
            )
            if deploy.paths_overlap(source_dir, prod_target_path):
                raise ValueError("Static site source directory must not overlap the recorded production directory.")
            if preview_dir is not None and deploy.paths_overlap(preview_dir, prod_target_path):
                raise ValueError("Preview target directory must not overlap the recorded production directory.")

    url_verified = False
    if verify_url:
        deploy.verify_published_url(preview_url, manifest)
        url_verified = True

    local_verified = False
    target_changed = False
    if preview_dir is not None:
        prior_preview = existing_record.get("preview") if existing_record else None
        managed_digest = (
            prior_preview["buildDigest"]
            if prior_preview is not None and prior_preview.get("targetDir") == resolved_preview_dir
            else None
        )
        target_changed = deploy.mirror_static_site(
            source_dir, preview_dir, digest, managed_digest=managed_digest
        )
        local_verified = True

    preview_stage = {
        "verified": True,
        "localVerified": local_verified,
        "urlVerified": url_verified,
        "date": chosen_date,
        "buildDigest": digest,
        "fileCount": manifest["fileCount"],
        "totalBytes": manifest["totalBytes"],
        "commitSha": commit_sha,
        "targetDir": resolved_preview_dir,
        "url": preview_url,
    }
    record = deploy.validate_deploy_record(
        {
            "schemaVersion": deploy.DEPLOY_SCHEMA_VERSION,
            "slug": slug,
            "preview": preview_stage,
            "production": existing_record["production"] if existing_record else None,
        },
        slug,
    )
    record_file = project / "DEPLOY.json"
    same_preview = (
        existing_record is not None
        and existing_record.get("preview") is not None
        and {k: v for k, v in existing_record["preview"].items() if k != "date"}
        == {k: v for k, v in preview_stage.items() if k != "date"}
        and (date_str is None or existing_record["preview"]["date"] == chosen_date)
    )

    if same_preview:
        chosen_date = existing_record["preview"]["date"]

    verified_targets = []
    if local_verified:
        verified_targets.append(f"`{resolved_preview_dir}`")
    if url_verified:
        verified_targets.append(preview_url)
    location_text = ", ".join(verified_targets)
    commit_text = f" (supplied commit `{commit_sha}`)" if commit_sha else ""
    proof_modes = []
    if local_verified:
        proof_modes.append("local directory readback")
    if url_verified:
        proof_modes.append("HTTPS published-file readback")
    blockers = []
    if preview_url and not url_verified:
        blockers.append(
            f"Unverified: remote preview URL {preview_url} was not fetched (pass --verify-url to verify live publication)."
        )
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: Verified static preview deploy digest `{digest}` ({manifest['fileCount']} file(s), {manifest['totalBytes']} bytes){commit_text} at {location_text}.\n"
        f"- Evidence: Verified via {' and '.join(proof_modes)}; recorded in `10 Projects/{slug}/DEPLOY.json` (`{digest}`).\n"
        f"- Decisions: Preview build `{digest}` verified.\n"
        f"- Open questions or blockers: {' '.join(blockers) or 'None.'}\n"
        f"- Next action: Inspect preview ({location_text}) and promote with `deploy-promote {slug} --digest {digest}`.\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )

    archived_path, record_updated = _deliver_deploy_stage(
        root, slug, "preview", record, existing_record, same_preview, handoff_content, date_str is not None,
    )

    return {
        "stage": "preview",
        "project": slug,
        "verified": True,
        "localVerified": local_verified,
        "urlVerified": url_verified,
        "buildDigest": digest,
        "fileCount": manifest["fileCount"],
        "totalBytes": manifest["totalBytes"],
        "commitSha": commit_sha,
        "targetDir": resolved_preview_dir,
        "url": preview_url,
        "updated": target_changed or record_updated,
        "targetChanged": target_changed,
        "recordFile": str(record_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
    }


def deploy_promote(
    root,
    slug,
    source_dir,
    expected_digest,
    prod_dir=None,
    prod_url=None,
    verify_url=False,
    commit_sha=None,
    date_str=None,
):
    project_slug(slug)
    deploy.validate_digest(expected_digest)
    if prod_dir is None and prod_url is None:
        raise ValueError("Provide a production target via --prod-dir or --prod-url with --verify-url.")
    if verify_url and prod_url is None:
        raise ValueError("--verify-url requires --prod-url.")
    if prod_dir is None and not verify_url:
        raise ValueError(
            "Cannot verify production publication from a URL and local hash alone; "
            "pass --prod-dir for local verification or --verify-url to read back the published HTTPS site."
        )
    if prod_url is not None:
        deploy.validate_https_url(prod_url, label="production URL")
    if commit_sha is not None:
        deploy.validate_commit_sha(commit_sha)
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    deploy.check_path_ancestors(root, "Workspace root must not pass through a symlink.")
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    require_file(project / "HANDOFF.md")
    _check_archive_dir_ready(root, slug)

    deploy.check_path_ancestors(
        source_dir,
        f"Static site source directory must not pass through a symlink: {source_dir}",
    )
    deploy.ensure_outside_workspace(root, source_dir, "source directory")
    resolved_prod_dir = None
    if prod_dir is not None:
        deploy.check_path_ancestors(
            prod_dir,
            f"Production target directory must not pass through a symlink: {prod_dir}",
        )
        deploy.ensure_outside_workspace(root, prod_dir, "production directory")
        resolved_prod_dir = str(prod_dir.resolve())

    existing_record = deploy.read_deploy_record(project)
    if existing_record is None or existing_record.get("preview") is None:
        raise ValueError(
            "Production promotion blocked: run and verify deploy-preview before switching production."
        )
    pending_handoff = existing_record.get("pendingHandoff")
    if isinstance(pending_handoff, dict) and pending_handoff.get("stage") == "preview":
        raise ValueError(
            "Production promotion blocked: interrupted preview deploy handoff is pending recovery; "
            "rerun deploy-preview first."
        )
    preview = existing_record["preview"]
    if prod_dir is not None and not preview["localVerified"]:
        raise ValueError("A local production switch requires a verified local preview directory.")
    if preview["buildDigest"] != expected_digest:
        raise ValueError(
            f"Production promotion blocked: requested digest {expected_digest} does not match "
            f"verified preview digest {preview['buildDigest']}."
        )
    if commit_sha is not None and preview["commitSha"] is not None and commit_sha != preview["commitSha"]:
        raise ValueError(
            "Production promotion blocked: commit SHA does not match the verified preview commit."
        )

    manifest = deploy.build_manifest(source_dir)
    if manifest["buildDigest"] != expected_digest:
        raise ValueError(
            "Production promotion blocked: source build directory changed after preview verification."
        )
    if preview["targetDir"] is not None:
        try:
            preview_target_path = deploy.validate_recorded_target_dir(
                root, preview["targetDir"], "recorded preview directory"
            )
        except ValueError as error:
            raise ValueError(
                f"Production promotion blocked: recorded preview directory failed verification ({error})."
            ) from None
        if prod_dir is not None and deploy.paths_overlap(preview_target_path, prod_dir):
            raise ValueError("Production target directory must not overlap the preview target directory.")
        if deploy.paths_overlap(source_dir, preview_target_path):
            raise ValueError("Static site source directory must not overlap the recorded preview directory.")
        try:
            preview_check = deploy.build_manifest(preview_target_path)
        except ValueError as error:
            raise ValueError(
                f"Production promotion blocked: recorded preview directory failed verification ({error})."
            ) from None
        if preview_check["buildDigest"] != expected_digest:
            raise ValueError(
                "Production promotion blocked: recorded preview directory no longer matches verified preview digest."
            )

    prior_prod = existing_record.get("production")
    prior_prod_dir = prior_prod.get("targetDir") if prior_prod is not None else None
    if prior_prod_dir is not None:
        try:
            prior_prod_path = deploy.validate_recorded_target_dir(
                root, prior_prod_dir, "recorded production directory"
            )
        except ValueError as error:
            raise ValueError(
                f"Production promotion blocked: recorded production directory failed verification ({error})."
            ) from None
        if deploy.paths_overlap(source_dir, prior_prod_path):
            raise ValueError("Static site source directory must not overlap the recorded production directory.")
        if (
            prod_dir is not None
            and prior_prod_path.resolve() != prod_dir.resolve()
            and deploy.paths_overlap(prod_dir, prior_prod_path)
        ):
            raise ValueError(
                "Production target directory must not overlap the previously recorded production directory."
            )

    url_verified = False
    if verify_url:
        deploy.verify_published_url(prod_url, manifest)
        url_verified = True

    effective_commit = commit_sha if commit_sha is not None else preview["commitSha"]
    local_verified = False
    target_changed = False
    if prod_dir is not None:
        managed_digest = (
            prior_prod["buildDigest"]
            if prior_prod is not None and prior_prod.get("targetDir") == resolved_prod_dir
            else None
        )
        target_changed = deploy.mirror_static_site(
            source_dir, prod_dir, expected_digest, managed_digest=managed_digest
        )
        local_verified = True

    production_stage = {
        "verified": True,
        "localVerified": local_verified,
        "urlVerified": url_verified,
        "date": chosen_date,
        "buildDigest": expected_digest,
        "previewDigest": preview["buildDigest"],
        "fileCount": manifest["fileCount"],
        "totalBytes": manifest["totalBytes"],
        "commitSha": effective_commit,
        "targetDir": resolved_prod_dir,
        "url": prod_url,
    }
    record = deploy.validate_deploy_record(
        {
            "schemaVersion": deploy.DEPLOY_SCHEMA_VERSION,
            "slug": slug,
            "preview": preview,
            "production": production_stage,
        },
        slug,
    )
    record_file = project / "DEPLOY.json"
    same_production = (
        existing_record.get("production") is not None
        and {k: v for k, v in existing_record["production"].items() if k != "date"}
        == {k: v for k, v in production_stage.items() if k != "date"}
        and (date_str is None or existing_record["production"]["date"] == chosen_date)
    )

    if same_production:
        chosen_date = existing_record["production"]["date"]

    verified_targets = []
    if local_verified:
        verified_targets.append(f"`{resolved_prod_dir}`")
    if url_verified:
        verified_targets.append(prod_url)
    location_text = ", ".join(verified_targets)
    commit_text = f" (supplied commit `{effective_commit}`)" if effective_commit else ""
    proof_modes = []
    if local_verified:
        proof_modes.append("local production directory readback")
    if url_verified:
        proof_modes.append("HTTPS published-file readback")
    blockers = []
    if prod_url and not url_verified:
        blockers.append(
            f"Unverified: remote production URL {prod_url} was not fetched (pass --verify-url to verify live publication)."
        )
    blockers_text = " ".join(blockers) if blockers else "None."
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: Promoted verified static build `{expected_digest}` ({manifest['fileCount']} file(s), {manifest['totalBytes']} bytes){commit_text} to production ({location_text}).\n"
        f"- Evidence: Matched verified preview digest `{preview['buildDigest']}` in `10 Projects/{slug}/DEPLOY.json` and verified via {' and '.join(proof_modes)}.\n"
        f"- Decisions: Switched production to preview-verified digest `{expected_digest}`.\n"
        f"- Open questions or blockers: {blockers_text}\n"
        f"- Next action: Smoke-check production ({location_text}) and record any post-release follow-up.\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )

    archived_path, record_updated = _deliver_deploy_stage(
        root, slug, "production", record, existing_record, same_production, handoff_content, date_str is not None,
    )

    return {
        "stage": "production",
        "project": slug,
        "verified": True,
        "localVerified": local_verified,
        "urlVerified": url_verified,
        "buildDigest": expected_digest,
        "previewDigest": preview["buildDigest"],
        "fileCount": manifest["fileCount"],
        "totalBytes": manifest["totalBytes"],
        "commitSha": effective_commit,
        "targetDir": resolved_prod_dir,
        "url": prod_url,
        "updated": target_changed or record_updated,
        "targetChanged": target_changed,
        "recordFile": str(record_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
    }


def deploy_status(
    root,
    slug=None,
    *,
    source_dir=None,
    commit_sha=None,
    check_local=False,
    shareable=False,
    require_promotion_ready=False,
):
    if check_local and shareable:
        raise ValueError("--check-local cannot be combined with --shareable.")
    if commit_sha is not None and source_dir is None:
        raise ValueError("--commit requires --source.")
    if require_promotion_ready and source_dir is None:
        raise ValueError("--require-promotion-ready requires --source.")
    if commit_sha is not None:
        deploy.validate_commit_sha(commit_sha)
    if slug is not None:
        project_slug(slug)
    root = Path(root)
    deploy.check_path_ancestors(root, "Workspace root must not pass through a symlink.")
    _validate_workspace_layout(root)
    target_slug = _select_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    deploy.check_path_ancestors(project, "Project directory must not pass through a symlink.")
    require_directory(project)
    for filename in PROJECT_FILES:
        require_file(project / filename)
    project_repository(project, expected_slug=target_slug)
    record_file = project / "DEPLOY.json"
    record = deploy.read_deploy_record(project, expected_slug=target_slug)
    return deploy.evaluate_deploy_status(
        target_slug,
        record,
        root=root,
        source_dir=Path(source_dir) if source_dir is not None else None,
        commit_sha=commit_sha,
        check_local=check_local,
        shareable=shareable,
        require_promotion_ready=require_promotion_ready,
        record_file=record_file,
    )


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


def record_handoff(
    root,
    slug,
    result,
    evidence,
    next_action,
    decision="None recorded.",
    blocker="None.",
    date_str=None,
):
    clean_result = _validate_single_line_text(result, "--result")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    target_slug = resolve_target_project(root, slug)
    handoff_file = root / "10 Projects" / target_slug / "HANDOFF.md"
    require_file(handoff_file)
    archive_dir = root / "90 Archive" / target_slug
    if archive_dir.is_symlink() or (archive_dir.exists() and not archive_dir.is_dir()):
        raise ValueError(f"Expected a real directory: {archive_dir}")

    content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: {clean_result}\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    existing_content = handoff_file.read_text(encoding="utf-8")
    existing_fields = _parse_handoff_text(existing_content)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_handoff = existing_content == content
    if date_str is None and prior_valid_date is not None:
        same_handoff = existing_content == content.replace(
            f"- Date: {chosen_date}\n", f"- Date: {prior_valid_date}\n", 1
        )
    if same_handoff:
        return {
            "project": target_slug,
            "date": prior_valid_date if (date_str is None and prior_valid_date is not None) else chosen_date,
            "handoff": str(handoff_file),
            "archivedHandoff": None,
            "updated": False,
        }

    archived_path = None
    has_meaningful_handoff = _has_meaningful_handoff(existing_content, existing_fields)
    if has_meaningful_handoff:
        archived_path, _ = _write_handoff_archive(root, target_slug, existing_content, existing_fields)
    write_verified_text(handoff_file, content, overwrite=True)
    return {
        "project": target_slug,
        "date": chosen_date,
        "handoff": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "updated": True,
    }


def _has_meaningful_handoff(text, fields):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return (
        bool(fields["Last verified result"])
        or any(fields[k] for k in HANDOFF_KEYS if k != "Date")
        or normalized.strip() != template("HANDOFF.md").strip()
    )


def handoff_log(
    root,
    slug=None,
    *,
    since=None,
    until=None,
    query=None,
    blockers_only=False,
    include_snapshots=False,
    limit=None,
    shareable=False,
):
    if slug is not None:
        project_slug(slug)
    clean_since = validate_iso_date(since) if since is not None else None
    clean_until = validate_iso_date(until) if until is not None else None
    if clean_since is not None and clean_until is not None and clean_since > clean_until:
        raise ValueError("--since cannot be after --until.")
    clean_query = _validate_single_line_text(query, "--query") if query is not None else None
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("--limit must be a positive integer.")

    root = Path(root)
    _check_no_symlink_ancestors(root, "Workspace root must not pass through a symlink.")
    _validate_workspace_layout(root)

    target_slug = _select_target_project(root, None) if slug is None else slug
    active_dir = root / "10 Projects" / target_slug
    has_active = active_dir.exists() or active_dir.is_symlink()
    if has_active:
        _check_no_symlink_ancestors(active_dir, "Project directory must not pass through a symlink.")
        require_directory(active_dir)
        for name in PROJECT_FILES:
            require_file(active_dir / name)
        project_repository(active_dir, expected_slug=target_slug)
        deploy.read_deploy_record(active_dir, expected_slug=target_slug)

    archive_dir = root / "90 Archive" / target_slug
    archive_verified = False
    if archive_dir.exists() or archive_dir.is_symlink():
        _check_no_symlink_ancestors(archive_dir, "Archive directory must not pass through a symlink.")
        _verify_archive_subtree(archive_dir)
        archive_verified = True

    handoff_archives = _collect_handoff_archives(root, target_slug, verified=archive_verified)
    snapshot_archives = _collect_project_archive_snapshots(root, target_slug, verified=archive_verified)
    if not has_active and not handoff_archives and not snapshot_archives:
        raise ValueError(f"Project does not exist in active projects or archive: {target_slug}")

    def _build_entry(source, file_path, raw_text, *, archive_date=None, sequence=None, snapshot_name=None):
        raw_fields = _parse_handoff_text(raw_text)
        recorded_date = status_cards.parse_handoff_date(raw_fields["Date"])
        effective_date = recorded_date or archive_date
        raw_blocker = raw_fields["Open questions or blockers"]
        has_blocker = raw_blocker.strip().lower() not in workspace_ops.EMPTY_BLOCKERS
        raw_map = {
            "result": raw_fields["Last verified result"],
            "evidence": raw_fields["Evidence"],
            "decisions": raw_fields["Decisions"],
            "blocker": raw_blocker,
            "nextAction": raw_fields["Next action"],
        }
        entry = {
            "source": source,
            "archived": source != "active",
            "file": file_path.relative_to(root).as_posix(),
            "snapshot": snapshot_name,
            "date": effective_date,
            "recordedDate": recorded_date,
            "archiveDate": archive_date,
            "sequence": sequence,
            "hasBlocker": has_blocker,
            "result": status_cards.shareable_text(raw_map["result"]) if shareable else raw_map["result"],
            "evidence": status_cards.shareable_text(raw_map["evidence"]) if shareable else raw_map["evidence"],
            "decisions": status_cards.shareable_text(raw_map["decisions"]) if shareable else raw_map["decisions"],
            "blocker": status_cards.shareable_text(raw_map["blocker"]) if shareable else raw_map["blocker"],
            "nextAction": status_cards.shareable_text(raw_map["nextAction"]) if shareable else raw_map["nextAction"],
        }
        return entry, raw_map

    all_records = []
    active_recorded = False
    if has_active:
        active_handoff = active_dir / "HANDOFF.md"
        active_text = active_handoff.read_text(encoding="utf-8")
        active_fields = _parse_handoff_text(active_text)
        if _has_meaningful_handoff(active_text, active_fields):
            active_recorded = True
            all_records.append(_build_entry("active", active_handoff, active_text))

    archived_records = []
    for arch_date, seq, entry_path in handoff_archives:
        arch_text = entry_path.read_text(encoding="utf-8")
        built = _build_entry("archived_handoff", entry_path, arch_text, archive_date=arch_date, sequence=seq)
        archived_records.append((
            (built[0]["date"] or "", arch_date, 0, seq, entry_path.name),
            built,
        ))

    if include_snapshots:
        for snap_date, snap_seq, snap_dir in snapshot_archives:
            _inspect_project_snapshot(snap_dir, target_slug)
            snap_handoff = snap_dir / "HANDOFF.md"
            snap_text = snap_handoff.read_text(encoding="utf-8")
            snap_fields = _parse_handoff_text(snap_text)
            if _has_meaningful_handoff(snap_text, snap_fields):
                built = _build_entry(
                    "archived_project",
                    snap_handoff,
                    snap_text,
                    archive_date=snap_date,
                    sequence=snap_seq,
                    snapshot_name=snap_dir.name,
                )
                archived_records.append((
                    (built[0]["date"] or "", snap_date, 1, snap_seq, snap_dir.name),
                    built,
                ))

    archived_records.sort(key=lambda item: item[0], reverse=True)
    all_records.extend(record for _, record in archived_records)

    blocker_count = sum(1 for entry, _ in all_records if entry["hasBlocker"])
    query_needle = clean_query.lower() if clean_query is not None else None
    matched = []
    for entry, raw_map in all_records:
        if clean_since is not None and (entry["date"] is None or entry["date"] < clean_since):
            continue
        if clean_until is not None and (entry["date"] is None or entry["date"] > clean_until):
            continue
        if blockers_only and not entry["hasBlocker"]:
            continue
        if query_needle is not None:
            if not any(
                (not shareable or entry[field] == raw_map[field]) and query_needle in entry[field].lower()
                for field in ("result", "evidence", "decisions", "blocker", "nextAction")
            ):
                continue
        matched.append(entry)

    matched_count = len(matched)
    truncated = limit is not None and matched_count > limit
    returned_items = matched[:limit] if limit is not None else matched

    return {
        "project": target_slug,
        "activeExists": has_active,
        "activeRecorded": active_recorded,
        "shareable": bool(shareable),
        "includeSnapshots": bool(include_snapshots),
        "snapshotCount": len(snapshot_archives),
        "totalCount": len(all_records),
        "matchedCount": matched_count,
        "returnedCount": len(returned_items),
        "truncated": truncated,
        "blockerCount": blocker_count,
        "filters": {
            "since": clean_since,
            "until": clean_until,
            "query": (
                status_cards.shareable_text(clean_query)
                if (shareable and clean_query is not None)
                else clean_query
            ),
            "blockersOnly": bool(blockers_only),
            "limit": limit,
        },
        "items": returned_items,
    }


def format_handoff_log_text(data):
    lines = [
        f"Handoff log ({data['project']}): showing {data['returnedCount']} of {data['matchedCount']} matched "
        f"({data['totalCount']} total, blockers={data['blockerCount']})"
    ]
    if not data["items"]:
        lines.append("- None.")
    else:
        for item in data["items"]:
            date_label = item["date"] or "undated"
            result_line = (item["result"] or "pending").splitlines()[0]
            next_line = (item["nextAction"] or "none").splitlines()[0]
            blocker_suffix = (
                f" | blocker={item['blocker'].splitlines()[0]}"
                if item["hasBlocker"] and item["blocker"]
                else ""
            )
            lines.append(
                f"- [{date_label}] ({item['source']}: {item['file']}) {result_line} -> next: {next_line}{blocker_suffix}"
            )
    return "\n".join(lines)


def task_list(
    root,
    slug=None,
    *,
    statuses=None,
    open_only=False,
    owner=None,
    query=None,
    shareable=False,
):
    if slug is not None:
        project_slug(slug)
    if open_only and statuses:
        raise ValueError("Pass either --open-only or --status, not both.")
    normalized_statuses = None
    if statuses:
        normalized_statuses = []
        for raw_status in statuses:
            bucket = markdown_docs.normalize_task_status_filter(raw_status)
            if bucket not in normalized_statuses:
                normalized_statuses.append(bucket)
    clean_owner = _validate_single_line_text(owner, "--owner") if owner is not None else None
    clean_query = _validate_single_line_text(query, "--query") if query is not None else None

    root = Path(root)
    if shareable:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        target_slug = _select_target_project(root, slug)
        project = root / "10 Projects" / target_slug
        workspace_ops._check_path_ancestors(project)
        for name in PROJECT_FILES:
            require_file(project / name)
        project_repository(project)
        deploy.read_deploy_record(project)
    else:
        target_slug = resolve_target_project(root, slug)
        project = root / "10 Projects" / target_slug

    tasks_file = project / "TASKS.md"
    require_file(tasks_file)
    raw_text = tasks_file.read_text(encoding="utf-8")
    if not markdown_docs.has_valid_task_table(raw_text):
        raise ValueError("TASKS.md does not contain a valid task table.")

    rows_with_lines = _iter_task_rows_with_lines(raw_text)
    counts = {bucket: 0 for bucket in markdown_docs.TASK_STATUS_BUCKETS}
    matched_counts = {bucket: 0 for bucket in markdown_docs.TASK_STATUS_BUCKETS}
    seen_tasks = set()
    duplicate_tasks = []
    matched_items = []

    owner_needle = clean_owner.lower() if clean_owner is not None else None
    query_needle = clean_query.lower() if clean_query is not None else None

    for line_idx, raw_item in rows_with_lines:
        bucket = markdown_docs.classify_task_status(raw_item["status"])
        counts[bucket] += 1
        raw_title = raw_item["task"]
        if raw_title in seen_tasks:
            if raw_title not in duplicate_tasks:
                duplicate_tasks.append(raw_title)
        else:
            seen_tasks.add(raw_title)

        entry = {
            "line": line_idx + 1,
            "task": status_cards.shareable_text(raw_title) if shareable else raw_title,
            "owner": status_cards.shareable_text(raw_item["owner"]) if shareable else raw_item["owner"],
            "evidence": status_cards.shareable_text(raw_item["evidence"]) if shareable else raw_item["evidence"],
            "status": status_cards.shareable_text(raw_item["status"]) if shareable else raw_item["status"],
            "statusBucket": bucket,
            "nextAction": status_cards.shareable_text(raw_item["nextAction"]) if shareable else raw_item["nextAction"],
        }
        if open_only and bucket == "done":
            continue
        if normalized_statuses is not None and bucket not in normalized_statuses:
            continue
        if owner_needle is not None:
            searchable_owner = entry["owner"] if (not shareable or entry["owner"] == raw_item["owner"]) else ""
            if owner_needle not in searchable_owner.lower():
                continue
        if query_needle is not None:
            if not any(
                (not shareable or entry[field] == raw_item[field]) and query_needle in entry[field].lower()
                for field in ("task", "evidence", "nextAction")
            ):
                continue
        matched_counts[bucket] += 1
        matched_items.append(entry)

    reported_duplicates = (
        list(dict.fromkeys(status_cards.shareable_text(item) for item in duplicate_tasks))
        if shareable
        else duplicate_tasks
    )

    return {
        "project": target_slug,
        "tasksFile": f"10 Projects/{target_slug}/TASKS.md" if shareable else str(tasks_file),
        "shareable": bool(shareable),
        "totalCount": len(rows_with_lines),
        "matchedCount": len(matched_items),
        "counts": counts,
        "matchedCounts": matched_counts,
        "duplicateTasks": reported_duplicates,
        "filters": {
            "statuses": normalized_statuses,
            "openOnly": bool(open_only),
            "owner": status_cards.shareable_text(clean_owner) if (shareable and clean_owner is not None) else clean_owner,
            "query": status_cards.shareable_text(clean_query) if (shareable and clean_query is not None) else clean_query,
        },
        "items": matched_items,
    }


def format_task_list_text(data):
    counts = data["counts"]
    summary_parts = [
        f"open={counts['open']}",
        f"in_progress={counts['in_progress']}",
        f"in_review={counts['in_review']}",
        f"done={counts['done']}",
    ]
    if counts.get("other", 0):
        summary_parts.append(f"other={counts['other']}")
    lines = [
        f"Tasks ({data['project']}): showing {data['matchedCount']} of {data['totalCount']} "
        f"({' '.join(summary_parts)})"
    ]
    if data["duplicateTasks"]:
        lines.append(f"Warning: duplicate task row(s): {', '.join(data['duplicateTasks'])}")
    if not data["items"]:
        lines.append("- None.")
    else:
        for item in data["items"]:
            lines.append(
                f"- [{item['status']}] {item['task']} (owner: {item['owner']}) -> {item['nextAction']}"
            )
    return "\n".join(lines)


def task_add(root, slug=None, task=None, owner=None, evidence=None, next_action=None, status="Open"):
    if slug is not None:
        project_slug(slug)
    clean_task = _validate_single_line_text(task, "--task")
    clean_owner = _validate_single_line_text(owner, "--owner")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_status = _validate_single_line_text(status, "--status")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    if _is_placeholder_task_row(clean_task, clean_owner, clean_evidence, clean_status):
        raise ValueError("Refusing to add the shipped placeholder Example task row.")

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    require_file(tasks_file)

    expected = {
        "task": clean_task,
        "owner": clean_owner,
        "evidence": clean_evidence,
        "status": clean_status,
        "nextAction": clean_next_action,
    }
    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_text = handle.read()
    if not markdown_docs.has_valid_task_table(existing_text):
        raise ValueError("TASKS.md does not contain a valid task table.")
    existing_rows = _iter_task_rows_with_lines(existing_text)
    matches = [item for _, item in existing_rows if item["task"] == clean_task]
    if len(matches) > 1:
        raise ValueError(f"Duplicate task rows already exist in TASKS.md for task: {clean_task}")
    if len(matches) == 1:
        if matches[0] == expected:
            return {
                "project": target_slug,
                "tasksFile": str(tasks_file),
                "updated": False,
                "item": expected,
            }
        raise ValueError(
            f"Task already exists in TASKS.md with different fields: {clean_task}. "
            "Use task-update to modify it."
        )

    row_line = _format_task_row(clean_task, clean_owner, clean_evidence, clean_status, clean_next_action)
    updated_text = _insert_task_table_row(existing_text, row_line)
    write_verified_text(tasks_file, updated_text, overwrite=True, newline="")
    reloaded, _ = parse_tasks(tasks_file)
    if expected not in reloaded:
        raise ValueError(f"Task readback verification failed in {tasks_file}")
    return {
        "project": target_slug,
        "tasksFile": str(tasks_file),
        "updated": True,
        "item": expected,
    }


def task_update(root, slug=None, task=None, status=None, owner=None, evidence=None, next_action=None):
    if slug is not None:
        project_slug(slug)
    clean_task = _validate_single_line_text(task, "--task")
    if status is None and owner is None and evidence is None and next_action is None:
        raise ValueError("Provide at least one field to update (--status, --owner, --evidence, or --next-action).")
    new_status = _validate_single_line_text(status, "--status") if status is not None else None
    new_owner = _validate_single_line_text(owner, "--owner") if owner is not None else None
    new_evidence = _validate_single_line_text(evidence, "--evidence") if evidence is not None else None
    new_next_action = _validate_single_line_text(next_action, "--next-action") if next_action is not None else None

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    require_file(tasks_file)

    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_text = handle.read()
    if not markdown_docs.has_valid_task_table(existing_text):
        raise ValueError("TASKS.md does not contain a valid task table.")
    existing_rows = _iter_task_rows_with_lines(existing_text)
    matches = [(line_idx, item) for line_idx, item in existing_rows if item["task"] == clean_task]
    if not matches:
        raise ValueError(f"Task not found in TASKS.md: {clean_task}")
    if len(matches) > 1:
        raise ValueError(f"Multiple rows match task in TASKS.md: {clean_task}")

    line_idx, current = matches[0]
    updated_item = {
        "task": current["task"],
        "owner": new_owner if new_owner is not None else current["owner"],
        "evidence": new_evidence if new_evidence is not None else current["evidence"],
        "status": new_status if new_status is not None else current["status"],
        "nextAction": new_next_action if new_next_action is not None else current["nextAction"],
    }
    if _is_placeholder_task_row(
        updated_item["task"], updated_item["owner"], updated_item["evidence"], updated_item["status"]
    ):
        raise ValueError("Refusing to convert a task into the shipped placeholder Example row.")
    if updated_item == current:
        return {
            "project": target_slug,
            "tasksFile": str(tasks_file),
            "updated": False,
            "item": updated_item,
        }

    lines = existing_text.splitlines(keepends=True)
    old_line = existing_text.splitlines()[line_idx]
    ending = lines[line_idx][len(old_line):]
    indent = old_line[:len(old_line) - len(old_line.lstrip(" "))]
    lines[line_idx] = indent + _format_task_row(
        updated_item["task"],
        updated_item["owner"],
        updated_item["evidence"],
        updated_item["status"],
        updated_item["nextAction"],
    )
    lines[line_idx] += ending
    updated_text = "".join(lines)
    write_verified_text(tasks_file, updated_text, overwrite=True, newline="")
    reloaded, _ = parse_tasks(tasks_file)
    if updated_item not in reloaded:
        raise ValueError(f"Task readback verification failed in {tasks_file}")
    return {
        "project": target_slug,
        "tasksFile": str(tasks_file),
        "updated": True,
        "item": updated_item,
    }


def close_session(
    root,
    slug,
    result,
    evidence,
    next_action,
    decision="None recorded.",
    blocker="None.",
    task=None,
    task_status=None,
    task_owner=None,
    task_evidence=None,
    task_next_action=None,
    date_str=None,
):
    if task is None and any(
        val is not None for val in (task_status, task_owner, task_evidence, task_next_action)
    ):
        raise ValueError("--task-status, --task-owner, --task-evidence, and --task-next-action require --task.")
    clean_result = _validate_single_line_text(result, "--result")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    clean_task = _validate_single_line_text(task, "--task") if task is not None else None
    clean_task_status = _validate_single_line_text(task_status, "--task-status") if task_status is not None else None
    clean_task_owner = _validate_single_line_text(task_owner, "--task-owner") if task_owner is not None else None
    clean_task_evidence = (
        _validate_single_line_text(task_evidence, "--task-evidence") if task_evidence is not None else None
    )
    clean_task_next = (
        _validate_single_line_text(task_next_action, "--task-next-action") if task_next_action is not None else None
    )
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    handoff_file = project / "HANDOFF.md"
    require_file(tasks_file)
    require_file(handoff_file)
    _check_archive_dir_ready(root, target_slug)

    # Plan TASKS.md mutation before archiving or mutating either file
    updated_tasks_text = None
    expected_task_item = None
    if clean_task is not None:
        with tasks_file.open(encoding="utf-8", newline="") as handle:
            existing_tasks_text = handle.read()
        existing_rows = _iter_task_rows_with_lines(existing_tasks_text)
        matches = [(line_idx, item) for line_idx, item in existing_rows if item["task"] == clean_task]
        if len(matches) > 1:
            raise ValueError(f"Multiple rows match task in TASKS.md: {clean_task}")
        if matches:
            line_idx, current = matches[0]
            expected_task_item = {
                "task": current["task"],
                "owner": clean_task_owner if clean_task_owner is not None else current["owner"],
                "evidence": clean_task_evidence if clean_task_evidence is not None else clean_evidence,
                "status": clean_task_status if clean_task_status is not None else "Done",
                "nextAction": clean_task_next if clean_task_next is not None else clean_next_action,
            }
            if _is_placeholder_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
            ):
                raise ValueError("Refusing to convert a task into the shipped placeholder Example row.")
            if expected_task_item != current:
                lines = existing_tasks_text.splitlines(keepends=True)
                old_line = existing_tasks_text.splitlines()[line_idx]
                ending = lines[line_idx][len(old_line):]
                indent = old_line[:len(old_line) - len(old_line.lstrip(" "))]
                lines[line_idx] = indent + _format_task_row(
                    expected_task_item["task"],
                    expected_task_item["owner"],
                    expected_task_item["evidence"],
                    expected_task_item["status"],
                    expected_task_item["nextAction"],
                ) + ending
                updated_tasks_text = "".join(lines)
        else:
            expected_task_item = {
                "task": clean_task,
                "owner": clean_task_owner if clean_task_owner is not None else "AIWA / Owner",
                "evidence": clean_task_evidence if clean_task_evidence is not None else clean_evidence,
                "status": clean_task_status if clean_task_status is not None else "Done",
                "nextAction": clean_task_next if clean_task_next is not None else clean_next_action,
            }
            if _is_placeholder_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
            ):
                raise ValueError("Refusing to add the shipped placeholder Example task row.")
            row_line = _format_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
                expected_task_item["nextAction"],
            )
            updated_tasks_text = _insert_task_table_row(existing_tasks_text, row_line)

    # Plan HANDOFF.md mutation
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: {clean_result}\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    with handoff_file.open(encoding="utf-8", newline="") as handle:
        original_handoff = handle.read()
    existing_handoff = original_handoff.replace("\r\n", "\n").replace("\r", "\n")
    existing_fields = _parse_handoff_text(existing_handoff)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_handoff = existing_handoff == handoff_content
    if date_str is None and prior_valid_date is not None:
        same_handoff = existing_handoff == handoff_content.replace(
            f"- Date: {chosen_date}\n", f"- Date: {prior_valid_date}\n", 1
        )

    archived_path = None
    if not same_handoff:
        has_meaningful_handoff = _has_meaningful_handoff(existing_handoff, existing_fields)
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(root, target_slug, original_handoff, existing_fields, newline="")

    task_updated = False
    if updated_tasks_text is not None:
        write_verified_text(tasks_file, updated_tasks_text, overwrite=True, newline="")
        reloaded, _ = parse_tasks(tasks_file)
        if expected_task_item not in reloaded:
            raise ValueError(f"Task readback verification failed in {tasks_file}")
        task_updated = True

    handoff_updated = False
    if not same_handoff:
        write_verified_text(handoff_file, handoff_content, overwrite=True)
        handoff_updated = True

    _validate_workspace(root)
    return {
        "project": target_slug,
        "date": prior_valid_date if (same_handoff and date_str is None and prior_valid_date is not None) else chosen_date,
        "updated": task_updated or handoff_updated,
        "taskUpdated": task_updated,
        "handoffUpdated": handoff_updated,
        "task": expected_task_item,
        "tasksFile": str(tasks_file),
        "handoffFile": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
    }


def _next_agents_backup_path(root, current_content, chosen_date):
    archive_root = root / "90 Archive"
    require_directory(archive_root)
    seq = 1
    while True:
        suffix = "" if seq == 1 else f"-{seq}"
        candidate = archive_root / f"AGENTS-{chosen_date}{suffix}.md"
        if candidate.is_symlink():
            raise ValueError(f"Expected a regular file: {candidate}")
        if not candidate.exists():
            return candidate, True
        require_file(candidate)
        if candidate.read_bytes() == current_content.encode("utf-8"):
            return candidate, False
        seq += 1


def upgrade_workspace(root, dry_run=False, claude_md=False, update_agents=False, date_str=None):
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace(root)

    planned = []
    for project in iter_project_dirs(root):
        config_file = project / "project.json"
        if not config_file.exists():
            repo_url = project_repository(project)
            planned.append({
                "action": "create-project-json",
                "project": project.name,
                "path": str(config_file),
                "repository": repo_url,
            })

    if claude_md:
        claude_file = root / "CLAUDE.md"
        if not claude_file.exists():
            planned.append({
                "action": "create-claude-md",
                "path": str(claude_file),
            })

    agents_file = root / "AGENTS.md"
    shipped_agents = template("AGENTS.md")
    with agents_file.open(encoding="utf-8", newline="") as handle:
        current_agents = handle.read()
    backup_target = None
    backup_needed = False
    if update_agents and current_agents.replace("\r\n", "\n").replace("\r", "\n") != shipped_agents:
        backup_target, backup_needed = _next_agents_backup_path(root, current_agents, chosen_date)
        if backup_needed:
            planned.append({
                "action": "backup-agents-md",
                "path": str(backup_target),
            })
        planned.append({
            "action": "update-agents-md",
            "path": str(agents_file),
            "backupPath": str(backup_target),
        })

    if dry_run or not planned:
        return {
            "workspace": str(root),
            "dryRun": dry_run,
            "updated": False,
            "plannedActions": planned,
            "appliedActions": [],
        }

    applied = []
    for step in planned:
        action = step["action"]
        if action == "create-project-json":
            write_verified_text(
                Path(step["path"]),
                format_project_config(step["project"], step["repository"]),
            )
            applied.append(step)
        elif action == "create-claude-md":
            write_verified_text(Path(step["path"]), template("CLAUDE.md"))
            applied.append(step)
        elif action == "backup-agents-md":
            write_verified_text(Path(step["path"]), current_agents, newline="")
            applied.append(step)
        elif action == "update-agents-md":
            write_verified_text(agents_file, shipped_agents, overwrite=True)
            applied.append(step)

    _validate_workspace(root)
    return {
        "workspace": str(root),
        "dryRun": False,
        "updated": bool(applied),
        "plannedActions": planned,
        "appliedActions": applied,
    }


def _handoff_matches_voice_id(fields, session_id):
    result = fields.get("Last verified result", "")
    for prefix in (
        f"Recorded voice session handoff `{session_id}`",
        f"Voice handoff `{session_id}`",
    ):
        if result in (prefix, f"{prefix}.", f"{prefix}:") or result.startswith(
            (f"{prefix} ", f"{prefix}: ", f"{prefix}. ")
        ):
            return True
    return False


def _scan_slug_voice_archive(root, slug, session_id):
    archive_dir = root / "90 Archive" / slug
    if not archive_dir.exists() and not archive_dir.is_symlink():
        return [], [], False
    _verify_archive_subtree(archive_dir)
    archived_projects = []
    for _, _, entry in _collect_project_archive_snapshots(root, slug, verified=True):
        for name in PROJECT_FILES:
            require_file(entry / name)
        project_repository(entry, expected_slug=slug)
        deploy.read_deploy_record(entry, expected_slug=slug)
        archived_projects.append(entry)

    standalone_handoffs = []
    handoff_candidates = _collect_handoff_archives(root, slug, verified=True)
    has_handoff_archive = bool(handoff_candidates)
    for _, _, entry in handoff_candidates:
        fields = _parse_handoff_text(entry.read_text(encoding="utf-8"))
        if _handoff_matches_voice_id(fields, session_id):
            standalone_handoffs.append((entry, fields))
    if len(standalone_handoffs) > 1:
        base_fields = standalone_handoffs[0][1]
        for _, other_fields in standalone_handoffs[1:]:
            for key in HANDOFF_KEYS:
                if key != "Date" and other_fields[key] != base_fields[key]:
                    raise ValueError(
                        f"Conflicting archived handoffs exist for voice session ID: {session_id}"
                    )
    return archived_projects, standalone_handoffs, bool(archived_projects or has_handoff_archive)


def _lookup_project_voice_handoff(root, slug, session_id, *, validate_active=False):
    project_slug(slug)
    active_dir = root / "10 Projects" / slug
    has_active = active_dir.exists() or active_dir.is_symlink()
    if has_active:
        require_directory(active_dir)
        for name in PROJECT_FILES:
            require_file(active_dir / name)
        if validate_active:
            project_repository(active_dir)
            deploy.read_deploy_record(active_dir)

    archived_projects, standalone_handoffs, has_archive = _scan_slug_voice_archive(
        root, slug, session_id
    )
    if not has_active and not has_archive:
        return None, False

    snapshots = []
    if has_active:
        snapshots.append((False, active_dir))
    for proj_dir in archived_projects:
        snapshots.append((True, proj_dir))

    task_prefix = f"Voice handoff `{session_id}`:"
    snap_records = []
    for is_archived_proj, snap_dir in snapshots:
        items, _ = parse_tasks(snap_dir / "TASKS.md")
        matching_items = [item for item in items if item["task"].startswith(task_prefix)]
        if len(matching_items) > 1:
            raise ValueError(f"Duplicate task rows exist for voice session ID: {session_id}")
        h_fields = parse_handoff(snap_dir / "HANDOFF.md")
        snap_handoff = h_fields if _handoff_matches_voice_id(h_fields, session_id) else None
        snap_records.append(
            (is_archived_proj, snap_dir, matching_items[0] if matching_items else None, snap_handoff)
        )

    task_snaps = [rec for rec in snap_records if rec[2] is not None]
    handoff_snaps = [rec for rec in snap_records if rec[3] is not None]
    if len(task_snaps) > 1:
        raise ValueError(f"Duplicate voice session records exist in project {slug}: {session_id}")
    if len(handoff_snaps) > 1:
        raise ValueError(f"Duplicate voice session handoffs exist in project {slug}: {session_id}")
    if not task_snaps:
        if handoff_snaps or standalone_handoffs:
            raise ValueError(
                f"Incomplete voice handoff record for {session_id} in project {slug}: missing task row."
            )
        return None, True

    is_archived_proj, snap_dir, task_item, snap_handoff = task_snaps[0]
    if handoff_snaps and handoff_snaps[0][1] != snap_dir:
        raise ValueError(
            f"Mismatched voice session snapshot records in project {slug}: {session_id}"
        )
    if snap_handoff is not None:
        handoff_path = snap_dir / "HANDOFF.md"
        handoff_fields = snap_handoff
        location = "archived_project" if is_archived_proj else "active"
        archived_handoff_path = standalone_handoffs[-1][0] if standalone_handoffs else (
            handoff_path if is_archived_proj else None
        )
        for _, st_fields in standalone_handoffs:
            for key in HANDOFF_KEYS:
                if key != "Date" and st_fields[key] != handoff_fields[key]:
                    raise ValueError(
                        f"Conflicting archived handoff exists for voice session ID: {session_id}"
                    )
    else:
        if not standalone_handoffs:
            raise ValueError(
                f"Incomplete voice handoff record for {session_id} in project {slug}: missing handoff record."
            )
        handoff_path, handoff_fields = standalone_handoffs[-1]
        archived_handoff_path = handoff_path
        location = "archived_project" if is_archived_proj else "archived_handoff"

    task_decision = task_item["task"][len(task_prefix):].strip()
    if not task_decision or task_decision != handoff_fields["Decisions"]:
        raise ValueError(
            f"Conflicting decision between TASKS.md and handoff for voice session ID {session_id} in project {slug}."
        )

    return (
        {
            "sessionId": session_id,
            "found": True,
            "project": slug,
            "location": location,
            "archived": location != "active",
            "projectArchived": is_archived_proj,
            "date": handoff_fields["Date"] or None,
            "status": task_item["status"],
            "owner": task_item["owner"],
            "decision": handoff_fields["Decisions"],
            "nextAction": task_item["nextAction"],
            "handoffNextAction": handoff_fields["Next action"],
            "blocker": handoff_fields["Open questions or blockers"],
            "evidence": handoff_fields["Evidence"],
            "result": handoff_fields["Last verified result"],
            "tasksFile": (snap_dir / "TASKS.md").relative_to(root).as_posix(),
            "handoffFile": handoff_path.relative_to(root).as_posix(),
            "archivedHandoff": (
                archived_handoff_path.relative_to(root).as_posix()
                if archived_handoff_path is not None
                else None
            ),
        },
        True,
    )


def voice_lookup(root, session_id, slug=None, projects=None):
    root = Path(root)
    if not isinstance(session_id, str) or not VOICE_SESSION_ID.fullmatch(session_id):
        raise ValueError(
            "Use a durable voice session ID (3-80 ASCII letters, digits, '.', '_', ':', or '-')."
        )
    scoped = slug is not None or projects is not None
    if scoped:
        _validate_workspace_layout(root)
        raw_slugs = []
        if slug is not None:
            raw_slugs.append(slug)
        if projects is not None:
            raw_slugs.extend(projects)
        selected_slugs = []
        seen = set()
        for raw in raw_slugs:
            validated = project_slug(raw)
            if validated not in seen:
                seen.add(validated)
                selected_slugs.append(validated)
        if not selected_slugs:
            raise ValueError("Specify at least one project slug with --project.")
        validate_active = True
    else:
        _validate_workspace(root)
        slug_set = {proj.name for proj in iter_project_dirs(root)}
        archive_root = root / "90 Archive"
        for entry in sorted(archive_root.iterdir()):
            if entry.is_symlink():
                raise ValueError(f"Archive path cannot use a symlink: {entry}")
            if entry.is_dir():
                require_directory(entry)
                if SLUG.fullmatch(entry.name):
                    slug_set.add(entry.name)
            else:
                require_file(entry)
        selected_slugs = sorted(slug_set)
        validate_active = False

    matches = []
    for candidate_slug in selected_slugs:
        record, exists = _lookup_project_voice_handoff(
            root, candidate_slug, session_id, validate_active=validate_active
        )
        if scoped and not exists:
            raise ValueError(f"Project does not exist in active projects or archive: {candidate_slug}")
        if record is not None:
            matches.append(record)

    if len(matches) > 1:
        found_projects = ", ".join(item["project"] for item in matches)
        raise ValueError(
            f"Ambiguous voice session ID {session_id}: found records in multiple projects ({found_projects}); pass --project <slug>."
        )
    if len(matches) == 1:
        return matches[0]
    return {
        "sessionId": session_id,
        "found": False,
        "project": None,
        "location": None,
        "archived": False,
        "projectArchived": False,
        "date": None,
        "status": None,
        "owner": None,
        "decision": None,
        "nextAction": None,
        "handoffNextAction": None,
        "blocker": None,
        "evidence": None,
        "result": None,
        "tasksFile": None,
        "handoffFile": None,
        "archivedHandoff": None,
    }


def format_voice_lookup_text(data):
    if not data["found"]:
        return f"Voice handoff not found: {data['sessionId']}"
    lines = [
        f"Voice handoff {data['sessionId']} ({data['project']}, {data['location']}):",
        f"- Date: {data['date'] or 'unknown'}",
        f"- Status: {data['status']}",
        f"- Owner: {data['owner']}",
        f"- Decision: {data['decision']}",
        f"- Next action: {data['nextAction']}",
    ]
    if data["handoffNextAction"] != data["nextAction"]:
        lines.append(f"- Recorded next action: {data['handoffNextAction']}")
    lines.extend(
        [
            f"- Blocker: {data['blocker']}",
            f"- Tasks file: {data['tasksFile']}",
            f"- Handoff file: {data['handoffFile']}",
        ]
    )
    return "\n".join(lines)


def voice_handoff(
    root,
    slug,
    session_id,
    decision,
    next_action,
    date_str=None,
    owner="AIWA / Owner",
    status="Done",
    blocker="None.",
    evidence=None,
):
    project_slug(slug)
    if not isinstance(session_id, str) or not VOICE_SESSION_ID.fullmatch(session_id):
        raise ValueError(
            "Use a durable voice session ID (3-80 ASCII letters, digits, '.', '_', ':', or '-')."
        )
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_owner = _validate_single_line_text(owner, "--owner")
    clean_status = _validate_single_line_text(status, "--status")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    clean_evidence = (
        _validate_single_line_text(evidence, "--evidence")
        if evidence is not None
        else f"ID `{session_id}` verified in `TASKS.md` and `HANDOFF.md`"
    )
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    tasks_file = project / "TASKS.md"
    handoff_file = project / "HANDOFF.md"
    require_file(tasks_file)
    require_file(handoff_file)

    expected_task = f"Voice handoff `{session_id}`: {clean_decision}"
    expected_item = {
        "task": expected_task,
        "owner": clean_owner,
        "evidence": clean_evidence,
        "status": clean_status,
        "nextAction": clean_next_action,
    }
    row_line = (
        f"| {_escape_markdown_table_cell(expected_task)} "
        f"| {_escape_markdown_table_cell(clean_owner)} "
        f"| {_escape_markdown_table_cell(clean_evidence)} "
        f"| {_escape_markdown_table_cell(clean_status)} "
        f"| {_escape_markdown_table_cell(clean_next_action)} |"
    )
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: Recorded voice session handoff `{session_id}`.\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )

    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_tasks_text = handle.read()
    existing_items, _ = markdown_docs.parse_tasks_text(existing_tasks_text)
    id_token = f"`{session_id}`"
    task_prefix = f"Voice handoff {id_token}:"
    matching_items = [item for item in existing_items if item["task"].startswith(task_prefix)]
    if len(matching_items) > 1:
        raise ValueError(f"Duplicate task rows already exist for voice session ID: {session_id}")
    if len(matching_items) == 1 and matching_items[0] != expected_item:
        raise ValueError(f"Conflicting task row already exists for voice session ID: {session_id}")

    with handoff_file.open(encoding="utf-8", newline="") as handle:
        raw_existing_handoff = handle.read()
    existing_handoff_text = raw_existing_handoff.replace("\r\n", "\n").replace("\r", "\n")
    existing_fields = _parse_handoff_text(existing_handoff_text)
    expected_fields = _parse_handoff_text(handoff_content)
    expected_result = expected_fields["Last verified result"]
    current_matches = existing_fields["Last verified result"] == expected_result

    archived_projects, standalone_handoffs, _ = _scan_slug_voice_archive(root, slug, session_id)
    archived_proj_matches = []
    for proj_dir in archived_projects:
        proj_items, _ = parse_tasks(proj_dir / "TASKS.md")
        proj_matching = [item for item in proj_items if item["task"].startswith(task_prefix)]
        if len(proj_matching) > 1:
            raise ValueError(f"Duplicate task rows already exist for voice session ID: {session_id}")
        proj_h_fields = parse_handoff(proj_dir / "HANDOFF.md")
        proj_h_match = proj_h_fields if _handoff_matches_voice_id(proj_h_fields, session_id) else None
        if proj_matching or proj_h_match is not None:
            archived_proj_matches.append((proj_dir, proj_matching, proj_h_match))

    if archived_proj_matches:
        if len(archived_proj_matches) > 1 or matching_items or current_matches:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        proj_dir, proj_matching, proj_h_match = archived_proj_matches[0]
        if len(proj_matching) != 1 or proj_matching[0] != expected_item:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        candidate_handoffs = []
        if proj_h_match is not None:
            candidate_handoffs.append((proj_dir / "HANDOFF.md", proj_h_match))
        candidate_handoffs.extend(standalone_handoffs)
        if not candidate_handoffs:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        arch_h_path, arch_h_fields = candidate_handoffs[0]
        for _, cand_fields in candidate_handoffs:
            for key in HANDOFF_KEYS:
                if key == "Date" and date_str is None:
                    continue
                if cand_fields[key] != expected_fields[key]:
                    raise ValueError(
                        f"Conflicting archived project record already exists for voice session ID: {session_id}"
                    )
        return {
            "sessionId": session_id,
            "project": slug,
            "date": arch_h_fields["Date"],
            "updated": False,
            "tasksUpdated": False,
            "handoffUpdated": False,
            "archivedHandoff": str(standalone_handoffs[-1][0] if standalone_handoffs else arch_h_path),
            "tasksFile": str(proj_dir / "TASKS.md"),
            "handoffFile": str(arch_h_path),
        }

    archived_path = None
    recorded_fields = existing_fields if current_matches else None
    if current_matches:
        for _, archived_fields in standalone_handoffs:
            for key in HANDOFF_KEYS:
                if key == "Date" and date_str is None:
                    continue
                if archived_fields[key] != expected_fields[key]:
                    raise ValueError(f"Conflicting archived handoff already exists for voice session ID: {session_id}")
    if not current_matches and standalone_handoffs:
        archived_path, recorded_fields = standalone_handoffs[-1]
    if recorded_fields is not None:
        for key in HANDOFF_KEYS:
            if key == "Date" and date_str is None:
                continue
            if recorded_fields[key] != expected_fields[key]:
                source = "archived handoff" if archived_path else "handoff"
                raise ValueError(f"Conflicting {source} already exists for voice session ID: {session_id}")

    # Validate TASKS.md insert target before archiving or mutating either file.
    updated_tasks_text = None
    if not matching_items:
        updated_tasks_text = _insert_task_table_row(existing_tasks_text, row_line)

    if recorded_fields is None:
        has_meaningful_handoff = _has_meaningful_handoff(existing_handoff_text, existing_fields)
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(
                root, slug, raw_existing_handoff, existing_fields, newline=""
            )

    tasks_updated = False
    if updated_tasks_text is not None:
        write_verified_text(tasks_file, updated_tasks_text, overwrite=True, newline="")
        tasks_updated = True

    handoff_updated = False
    if recorded_fields is None:
        write_verified_text(handoff_file, handoff_content, overwrite=True)
        handoff_updated = True

    return {
        "sessionId": session_id,
        "project": slug,
        "date": recorded_fields["Date"] if recorded_fields else chosen_date,
        "updated": tasks_updated or handoff_updated,
        "tasksUpdated": tasks_updated,
        "handoffUpdated": handoff_updated,
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "tasksFile": str(tasks_file),
        "handoffFile": str(handoff_file),
    }


def review_handoff(root, slug, number, repository=None, question=None):
    project_slug(slug)
    if number < 1:
        raise ValueError("Use a positive pull request number.")
    clean_question = _validate_single_line_text(question, "--question", required=False) if question is not None else ""
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    if repository is not None:
        owner_repo = owner_repo_slug(repository)
    else:
        url = repository_url(project)
        owner_repo = url[len("https://github.com/"):]
    report = integrations.pull_request_report(owner_repo, number)
    pr_url = report.get("url") or f"https://github.com/{owner_repo}/pull/{number}"
    head = report["headRefOid"]
    state = report.get("state", "UNKNOWN")
    draft_label = "draft" if report.get("isDraft") else "ready"
    open_items = []
    if report["checksReported"]:
        parts = []
        for label in report.get("failingChecks", ()):
            parts.append(label)
            open_items.append(f"CI blocker: {label}.")
        for label in report.get("pendingChecks", ()):
            parts.append(label)
            open_items.append(f"CI pending: {label}.")
        for label in report.get("passingChecks", ()):
            parts.append(label)
        check_summary = ", ".join(parts) if parts else "checks reported"
    else:
        check_summary = "no CI checks reported (unverified)"
    if clean_question:
        open_items.append(clean_question)
    if not report["checksReported"]:
        open_items.append("Unverified: no CI checks reported on this PR head.")
    blockers_text = " ".join(open_items) if open_items else "None."
    today = datetime.date.today().isoformat()
    content = (
        "# Latest handoff\n\n"
        f"- Date: {today}\n"
        f"- Last verified result: PR #{number} ({pr_url}) at head `{head}` ({state}, {draft_label}).\n"
        f"- Evidence: Verified via `pr-status {owner_repo} {number}`; CI checks: {check_summary}.\n"
        f"- Decisions: Recorded review handoff for `{owner_repo}` PR #{number}.\n"
        f"- Open questions or blockers: {blockers_text}\n"
        f"- Next action: Review PR #{number} at commit `{head}`.\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    handoff_file = project / "HANDOFF.md"
    require_file(handoff_file)
    existing_content = handoff_file.read_text(encoding="utf-8")
    existing_fields = _parse_handoff_text(existing_content)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_review = existing_content == content
    if prior_valid_date is not None:
        same_review = existing_content == content.replace(
            f"- Date: {today}\n", f"- Date: {prior_valid_date}\n", 1
        )
    archived_path = None
    if not same_review:
        has_meaningful_handoff = (
            bool(existing_fields["Last verified result"])
            or any(existing_fields[k] for k in HANDOFF_KEYS if k != "Date")
            or existing_content.strip() != template("HANDOFF.md").strip()
        )
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(
                root, slug, existing_content, existing_fields
            )
        write_verified_text(handoff_file, content, overwrite=True)
    return {
        "handoff": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "repository": owner_repo,
        "number": number,
        "headRefOid": head,
        "checksReported": report["checksReported"],
        "checksState": report.get("checksState", "no_checks"),
    }


def render_report_markdown(report_data):
    lines = [
        f"# Workspace status report ({report_data['date']})",
        "",
        "## Verified",
    ]
    for item in report_data["verified"]:
        lines.append(f"- {item}")
    lines.extend(["", "## Unverified or blocked"])
    if report_data["unverified"]:
        for item in report_data["unverified"]:
            lines.append(f"- {item}")
    else:
        lines.append("- None.")
    lines.extend(["", "## Projects"])
    for proj in report_data["projects"]:
        counts = proj["taskCounts"]
        last = (proj["handoff"]["Last verified result"] or "pending").splitlines()[0]
        next_step = (proj["handoff"]["Next action"] or "none").splitlines()[0]
        lines.append(
            f"- `{proj['slug']}`: open={counts['open']}, in_progress={counts['in_progress']}, "
            f"in_review={counts['in_review']}, done={counts['done']} | "
            f"last: {last} | next: {next_step}"
        )
    rollup = report_data.get("milestoneRollup")
    if rollup is not None:
        lines.extend([
            "",
            "## Milestones and dependencies",
            "",
            "| Milestone | Status | Projects | Blocked | Open tasks | Done tasks |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for item in rollup["milestones"]:
            lines.append(
                f"| `{item['milestone']}` | {item['status']} | {item['projectCount']} | "
                f"{item['blockedProjects']} | {item['openTasks']} | {item['doneTasks']} |"
            )
        for item in rollup["milestones"]:
            for proj in item["projects"]:
                notes = []
                if proj["dependsOn"]:
                    notes.append("depends on " + ", ".join(f"`{dep}`" for dep in proj["dependsOn"]))
                if proj["blockedBy"]:
                    notes.append("blocked by " + ", ".join(f"`{dep}`" for dep in proj["blockedBy"]))
                if proj["missingDependencies"]:
                    notes.append("missing " + ", ".join(f"`{dep}`" for dep in proj["missingDependencies"]))
                if proj["inCycle"]:
                    notes.append("in dependency cycle")
                if notes:
                    lines.append(
                        f"- `{proj['slug']}` (`{item['milestone']}`, {proj['state']}): {'; '.join(notes)}"
                    )
        for cyc in rollup["dependencyCycles"]:
            lines.append(f"- Cycle: `{' -> '.join(cyc)}`")
    if report_data["pullRequestQueue"] is not None:
        lines.extend(["", "## Pull request queue"])
        for entry in report_data["pullRequestQueue"]["repositories"]:
            repo = entry["repository"]
            if not entry["ok"]:
                lines.append(f"- `{repo}`: ERROR — {entry['error']}")
            elif not entry["pullRequests"]:
                lines.append(f"- `{repo}`: 0 open pull requests")
            else:
                for pr in entry["pullRequests"]:
                    checks_state = pr.get("checksState") or (
                        "passing" if pr.get("checksReported") else "no_checks"
                    )
                    if checks_state == "failing":
                        details = ", ".join(pr.get("failingChecks") or ("FAILURE",))
                        checks = f"CI failing — blocker: {details}"
                    elif checks_state == "pending":
                        details = ", ".join(pr.get("pendingChecks") or ("PENDING",))
                        checks = f"CI pending: {details}"
                    elif checks_state == "passing":
                        details = ", ".join(pr.get("passingChecks") or ("SUCCESS",))
                        checks = f"CI passing: {details}"
                    else:
                        checks = "no CI checks reported"
                    lines.append(f"- `{repo}` #{pr['number']} (`{pr['headRefOid']}`): {pr.get('title', '').strip()} ({checks})")
    return "\n".join(lines) + "\n"


def scheduled_report(
    root,
    include_github=False,
    write_inbox=False,
    output_path=None,
    date_str=None,
    *,
    projects=None,
    scope_path=None,
    milestone=None,
):
    if (projects is not None) != (scope_path is not None):
        raise ValueError("Pass --project and --scope together when scoping a report.")
    if milestone is not None and scope_path is None:
        raise ValueError("--milestone requires --project and --scope.")
    report_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    milestone_rollup = None
    selected_slugs = None
    scope = None
    if scope_path is not None:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        scope = workspace_ops.read_project_scope(scope_path, root=root)
        milestone_rollup = workspace_ops.build_milestone_rollup(
            root,
            projects=projects,
            scope=scope,
            milestone_filter=milestone,
        )
        for authorized_slug in dict.fromkeys(projects):
            proj_dir = root / "10 Projects" / authorized_slug
            for name in PROJECT_FILES:
                require_file(proj_dir / name)
            project_repository(proj_dir)
            deploy.read_deploy_record(proj_dir)
        selected_slugs = {
            proj["slug"]
            for m in milestone_rollup["milestones"]
            for proj in m["projects"]
        }
    is_scoped = milestone_rollup is not None
    summary = workspace_summary(root, selected_slugs=selected_slugs)
    if is_scoped:
        for proj in summary["projects"]:
            slug = proj["slug"]
            proj["handoff"] = {
                key: status_cards.shareable_text(val) for key, val in proj["handoff"].items()
            }
            proj["openTasks"] = [
                {key: status_cards.shareable_text(val) for key, val in item.items()}
                for item in proj["openTasks"]
            ]
            deploy_info = proj.get("deploy")
            if deploy_info and deploy_info.get("configured"):
                approved_preview = (
                    scope[slug].get("previewUrl")
                    if isinstance(scope.get(slug), dict)
                    else None
                )
                for stage_name in ("preview", "production"):
                    stage = deploy_info.get(stage_name)
                    if stage is None:
                        continue
                    stage["targetDir"] = None
                    stage["hasUrl"] = bool(stage.get("url"))
                    if not (stage_name == "preview" and approved_preview and stage.get("url") == approved_preview):
                        stage["url"] = None
        verified = [f"Scoped workspace report verified ({summary['projectCount']} project(s))."]
    else:
        verified = [f"Workspace layout valid ({summary['projectCount']} project(s))."]
    unverified = []
    if milestone_rollup is not None:
        for cyc in milestone_rollup["dependencyCycles"]:
            unverified.append(f"Blocker: dependency cycle detected (`{' -> '.join(cyc)}`).")
        for entry in milestone_rollup["missingDependencies"]:
            unverified.append(
                f"Project `{entry['project']}` depends on a project `{entry['missingDependency']}`."
            )
        for m in milestone_rollup["milestones"]:
            for proj_rollup in m["projects"]:
                if proj_rollup["blockedBy"]:
                    deps_fmt = ", ".join(f"`{dep}`" for dep in proj_rollup["blockedBy"])
                    unverified.append(
                        f"Project `{proj_rollup['slug']}` is blocked by incomplete upstream dependency ({deps_fmt})."
                    )
        if not milestone_rollup["dependencyCycles"] and not milestone_rollup["missingDependencies"]:
            verified.append(
                f"Cross-project dependency graph verified ({len(milestone_rollup['milestones'])} milestone(s), "
                "0 cycles, 0 missing dependencies)."
            )
    linked_repos = {}
    for proj in summary["projects"]:
        slug = proj["slug"]
        if proj["handoff"]["Last verified result"]:
            first_line = proj["handoff"]["Last verified result"].splitlines()[0]
            verified.append(f"Project `{slug}` handoff recorded: {first_line}")
        else:
            unverified.append(f"Project `{slug}` has no verified result recorded in HANDOFF.md.")
        if proj["repository"]:
            repo = proj["repository"][len("https://github.com/"):]
            linked_repos.setdefault(repo, []).append(slug)
            if proj["checkout"]["status"] == "verified":
                verified.append(f"Project `{slug}` local Git checkout verified.")
            elif proj["checkout"]["status"] == "not_checked":
                unverified.append(f"Project `{slug}` local checkout was not inspected.")
            elif proj["checkout"]["status"] == "invalid":
                unverified.append(f"Project `{slug}` recorded Git checkout failed verification.")
            else:
                unverified.append(f"Project `{slug}` has no machine-local Git checkout registered.")
        deploy_info = proj.get("deploy")
        if deploy_info and deploy_info.get("configured"):
            if deploy_info.get("pendingHandoff"):
                unverified.append(
                    f"Project `{slug}` has an interrupted {deploy_info['pendingHandoff']} deploy handoff pending recovery."
                )
            for stage_name in ("preview", "production"):
                stage = deploy_info.get(stage_name)
                if stage is None:
                    continue
                short = stage["buildDigest"][:12]
                if stage["localStatus"] == "verified":
                    verified.append(f"Project `{slug}` local {stage_name} deploy verified (`{short}`).")
                elif stage["localStatus"] == "not_checked":
                    unverified.append(f"Project `{slug}` local {stage_name} deployment was not inspected.")
                elif stage["localStatus"] in ("drifted", "invalid"):
                    unverified.append(
                        f"Project `{slug}` local {stage_name} deploy target failed verification ({stage['localStatus']})."
                    )
                has_stage_url = bool(stage.get("hasUrl") if is_scoped else stage.get("url"))
                if has_stage_url:
                    url_label = f"{stage['url']}, `{short}`" if stage.get("url") else f"`{short}`"
                    if stage["urlVerified"]:
                        verified.append(f"Project `{slug}` {stage_name} URL verification recorded on {stage['date']} ({url_label}); not fetched by this report.")
                    else:
                        msg_url = f" ({stage['url']})" if stage.get("url") else ""
                        unverified.append(f"Project `{slug}` {stage_name} URL{msg_url} was not fetched/verified.")
                stage.pop("hasUrl", None)
            preview = deploy_info.get("preview")
            prod = deploy_info.get("production")
            if preview is not None and prod is None:
                unverified.append(
                    f"Project `{slug}` preview `{preview['buildDigest'][:12]}` is recorded but not yet promoted to production."
                )
            elif preview is not None and prod is not None:
                if deploy_info.get("inSync"):
                    verified.append(f"Project `{slug}` preview and production digests match (`{prod['buildDigest'][:12]}`).")
                elif deploy_info["recordedDigestsMatch"]:
                    unverified.append(
                        f"Project `{slug}` has matching recorded digests but current preview-production parity "
                        "could not be verified."
                    )
                else:
                    unverified.append(
                        f"Project `{slug}` preview `{preview['buildDigest'][:12]}` differs from production "
                        f"`{prod['buildDigest'][:12]}` (promotion pending)."
                    )
    queue_data = None
    if linked_repos:
        if include_github:
            queue_data = integrations.pull_request_queue(linked_repos)
            for entry in queue_data["repositories"]:
                repo = entry["repository"]
                if not entry["ok"]:
                    unverified.append(f"GitHub queue for `{repo}` failed: {entry['error']}")
                else:
                    verified.append(
                        f"GitHub queue for `{repo}` read ({len(entry['pullRequests'])} open PR(s))."
                    )
                    for pr in entry["pullRequests"]:
                        if is_scoped:
                            pr["title"] = status_cards.shareable_text(pr.get("title", ""))
                            # Raw check-run metadata can include machine-specific paths and URLs.
                            pr.pop("statusCheckRollup", None)
                            for field in ("failingChecks", "pendingChecks", "passingChecks"):
                                if field in pr:
                                    pr[field] = [status_cards.shareable_text(label) for label in pr[field]]
                        pr_ref = f"`{repo}` PR #{pr['number']} (`{pr['headRefOid']}`)"
                        checks_state = pr.get("checksState") or (
                            "passing" if pr.get("checksReported") else "no_checks"
                        )
                        if checks_state == "failing":
                            details = ", ".join(pr.get("failingChecks") or ("FAILURE",))
                            unverified.append(
                                f"Blocker: {pr_ref} has failing CI checks ({details})."
                            )
                        elif checks_state == "pending":
                            details = ", ".join(pr.get("pendingChecks") or ("PENDING",))
                            unverified.append(
                                f"{pr_ref} has pending CI checks ({details})."
                            )
                        elif checks_state == "passing":
                            details = ", ".join(pr.get("passingChecks") or ("SUCCESS",))
                            verified.append(
                                f"{pr_ref} passed CI checks ({details})."
                            )
                        else:
                            unverified.append(
                                f"{pr_ref} has no CI checks reported."
                            )
        else:
            unverified.append("Remote GitHub PR status was not queried (pass --include-github to opt in).")
    report_data = {
        "date": report_date,
        "workspace": None if is_scoped else summary["workspace"],
        "activeProject": summary["activeProject"],
        "projectCount": summary["projectCount"],
        "taskTotals": summary["taskTotals"],
        "verified": verified,
        "unverified": unverified,
        "projects": summary["projects"],
        "milestoneRollup": milestone_rollup,
        "pullRequestQueue": queue_data,
        "writtenFiles": [],
    }
    markdown = render_report_markdown(report_data)
    targets = []
    if write_inbox:
        inbox_target = root / "00 Inbox" / f"status-report-{report_date}.md"
        targets.append((inbox_target, f"00 Inbox/status-report-{report_date}.md" if is_scoped else str(inbox_target)))
    if output_path is not None:
        targets.append((output_path, output_path.name if is_scoped else str(output_path)))
    for target, reported_path in targets:
        if is_scoped:
            workspace_ops._check_path_ancestors(target)
        updated = write_idempotent_output(target, markdown)
        report_data["writtenFiles"].append({"path": reported_path, "updated": updated})
    return report_data, markdown


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("init", "initialize a new or empty folder"),
        ("new", "create a project without replacing any existing files"),
        ("check", "check the workspace layout without writing"),
        ("clone", "clone the linked GitHub repository outside the workspace"),
        ("select", "record the default active project in 99 System/ACTIVE_PROJECT"),
        ("checkout-path", "print and verify the machine-local Git checkout path for a project"),
        ("archive-handoff", "copy a verified project HANDOFF.md into 90 Archive/<slug>/"),
    ):
        cli = sub.add_parser(command, help=help_text)
        cli.add_argument("root", type=Path)
        if command == "init":
            cli.add_argument("--claude-md", action="store_true", help="also write CLAUDE.md delegating to AGENTS.md")
        if command in ("new", "clone", "select", "checkout-path", "archive-handoff"):
            cli.add_argument("slug")
        if command == "new":
            cli.add_argument("--github", help="link an HTTPS GitHub repository")
        if command == "clone":
            cli.add_argument("destination", type=Path)
        if command == "archive-handoff":
            cli.add_argument("--date", help="ISO date YYYY-MM-DD for the archive filename")

    cli = sub.add_parser("doctor", help="diagnose local setup without writing")
    cli.add_argument("--root", type=Path)
    cli.add_argument("--workspace-parent", type=Path)
    cli.add_argument("--require-git", action="store_true")
    cli.add_argument("--discover-drive", action="store_true")
    cli.add_argument("--drive-search-root", type=Path)
    cli.add_argument("--sync-search-root", type=Path, help="explicit directory to inspect for synced folders across providers")
    cli.add_argument("--sync-provider", dest="sync_providers", action="append", choices=workspace_ops.KNOWN_SYNC_PROVIDERS, help="filter sync discovery in doctor by provider (repeatable)")
    cli.add_argument("--github", help="validate a GitHub HTTPS repository URL")
    cli.add_argument("--check-remote", action="store_true", help="verify read access to --github via git ls-remote")
    cli.add_argument("--hints", action="store_true", help="print read-only repair hints for reported issues")
    cli.add_argument("--json", action="store_true", help="print structured JSON diagnostics and hints")

    cli = sub.add_parser("discover-drive", help="discover local Google Drive for desktop paths without writing")
    cli.add_argument("--search-root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("discover-sync", help="discover local synced folders across cloud/sync providers without writing")
    cli.add_argument("--search-root", type=Path, required=True, help="explicit directory to inspect for sync folders")
    cli.add_argument("--provider", dest="providers", action="append", choices=workspace_ops.KNOWN_SYNC_PROVIDERS, help="filter by sync provider (repeatable)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("milestones", help="summarize cross-project milestones, blockers, and dependencies without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", required=True, action="append", help="selected project slug (repeatable)")
    cli.add_argument("--scope", required=True, type=Path, help="verified local project classification mapping")
    cli.add_argument("--milestone", help="optional milestone name filter")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("preview-verify", help="verify a static-site preview URL against expected markers or SHA-256 without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", required=True, help="project with a verified preview record")
    cli.add_argument("--scope", required=True, type=Path, help="verified local project classification mapping")
    cli.add_argument("--build-dir", required=True, type=Path, help="expected public build directory")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("setup", help="initialize a workspace and create or reuse one project")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--github")
    cli.add_argument("--checkout", type=Path, help="clone or verify the Git checkout outside the workspace")
    cli.add_argument("--claude-md", action="store_true", help="also ensure CLAUDE.md exists in the workspace root")

    cli = sub.add_parser("docs-read", help="read a Google Doc and its current revision")
    cli.add_argument("document_id")
    cli.add_argument("--tab", help="target tab ID when reading a multi-tab document")
    cli.add_argument("--all-tabs", action="store_true", help="read all tabs and child tabs")

    cli = sub.add_parser("docs-append", help="append stdin to a Google Doc with a revision guard")
    cli.add_argument("document_id")
    cli.add_argument("--revision", required=True)
    cli.add_argument("--tab", help="target tab ID when appending to a multi-tab document")

    cli = sub.add_parser("pr-status", help="report a GitHub PR head and its CI checks")
    cli.add_argument("repository", help="owner/repository")
    cli.add_argument("number", type=int)

    cli = sub.add_parser("pr-queue", help="report open PR heads across linked or specified GitHub repositories")
    cli.add_argument("root", nargs="?", type=Path, help="optional workspace root to scan linked repositories")
    cli.add_argument("--repo", action="append", default=[], help="explicit owner/repository target (repeatable)")

    cli = sub.add_parser("inbox-check", help="read-only discovery of inter-assistant handoff PRs and ACK/RESULT receipts")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name in '[handoff to RECEIVER] ' (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--pending-only", action="store_true", help="only include handoffs without a verified RESULT receipt")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-lookup", help="read-only lookup of one inter-assistant handoff PR at an exact request head SHA")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-ack", help="idempotently post and readback-verify an ACK receipt for an exact PR head")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--dry-run", action="store_true", help="validate PR head, trust rules, and login without posting")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-result", help="idempotently post and readback-verify a RESULT receipt for an exact PR head")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--result-sha", required=True, help="exact 40-char verified result commit SHA in the repository")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--allow-without-ack", action="store_true", help="allow posting a RESULT receipt even if no ACK exists")
    cli.add_argument("--dry-run", action="store_true", help="validate PR head, result commit, and login without posting")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-config", help="configure, preview, or inspect read-only project inbox settings in project.json")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--repo", help="GitHub owner/repository (defaults to project's linked repository)")
    cli.add_argument("--sender", help="approved sender GitHub login")
    cli.add_argument("--receiver", help="designated receiver name in '[handoff to RECEIVER] '")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts (defaults to --sender)")
    cli.add_argument("--base", help="approved base branch (default: main)")
    cli.add_argument("--dry-run", action="store_true", help="preview configuration changes without writing")
    cli.add_argument("--disable", action="store_true", help="remove saved inbox settings so the project stays local-only")
    cli.add_argument("--show", action="store_true", help="print saved inbox settings without writing")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("demo", help="run a zero-setup 10-second offline walkthrough of the core handoff loop")
    cli.add_argument("--keep", type=Path, help="optional new directory path to keep the generated demo workspace")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status", help="print a concise read-only workspace status overview")
    cli.add_argument("root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("summary", help="summarize tasks, handoffs, and checkouts across projects")
    cli.add_argument("root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("start", help="read the selected or active project's brief, tasks, and latest handoff without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status-card", help="render a phone-friendly shareable status card for one project without local paths")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--output", type=Path, help="optional output path for the rendered Markdown card")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status-index", help="render a read-only one-page index of explicitly selected project status cards")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", action="append", required=True, help="explicit project slug to include (repeatable)")
    cli.add_argument("--observed-at", help="observation ISO date YYYY-MM-DD (defaults to today)")
    cli.add_argument("--stale-days", type=int, default=status_cards.DEFAULT_STALE_DAYS, help="days after which a project update is marked stale (default: 7)")
    cli.add_argument("--card-base-url", help="optional HTTPS base URL prefix for card links (default: relative cards/)")
    cli.add_argument("--output", type=Path, help="optional output path for the rendered Markdown index")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("note", help="create a readback-verified dated note in 00 Inbox without overwriting")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="note slug for 00 Inbox/<date>-<slug>.md")
    cli.add_argument("--title", required=True, help="single-line note heading")
    cli.add_argument("--body", help="note body text (mutually exclusive with --stdin)")
    cli.add_argument("--stdin", action="store_true", help="read note body from stdin")
    cli.add_argument("--project", help="optional linked project slug in 10 Projects")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("note-list", help="list dated Markdown notes in 00 Inbox without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", help="optional project slug filter")
    cli.add_argument("--limit", type=int, help="maximum number of newest notes to return")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("handoff", help="archive prior meaningful HANDOFF.md and record a verified work handoff")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--result", required=True, help="last verified result (single line)")
    cli.add_argument("--evidence", required=True, help="file path, commit SHA, or check supporting the result")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--decision", default="None recorded.", help="decisions recorded for future work")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser(
        "handoff-log",
        help="inspect and filter a project's latest and archived handoffs without writing",
    )
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--since", help="inclusive start ISO date YYYY-MM-DD")
    cli.add_argument("--until", help="inclusive end ISO date YYYY-MM-DD")
    cli.add_argument("--query", help="case-insensitive substring filter across result, evidence, decisions, blocker, and next action")
    cli.add_argument("--blockers-only", action="store_true", help="only include handoffs with an active question or blocker")
    cli.add_argument("--include-snapshots", action="store_true", help="also include HANDOFF.md from archived project snapshots in 90 Archive/<slug>/")
    cli.add_argument("--limit", type=int, help="maximum number of newest matching handoffs to return")
    cli.add_argument("--shareable", action="store_true", help="omit machine-local filesystem references and credentialed URLs")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("close", help="run verified aiwa-close: update TASKS.md, archive and write HANDOFF.md, and validate workspace")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--result", required=True, help="last verified result (single line)")
    cli.add_argument("--evidence", required=True, help="file path, commit SHA, or check supporting the result")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--decision", default="None recorded.", help="decisions recorded for future work")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--task", help="optional task name to update or add in TASKS.md")
    cli.add_argument("--task-status", help="status for --task (default: Done)")
    cli.add_argument("--task-owner", help="owner override for --task")
    cli.add_argument("--task-evidence", help="evidence override for --task (defaults to --evidence)")
    cli.add_argument("--task-next-action", help="next-action override for --task (defaults to --next-action)")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("upgrade", help="safely upgrade an existing workspace without overwriting user project files")
    cli.add_argument("root", type=Path)
    cli.add_argument("--dry-run", action="store_true", help="report planned upgrades without modifying any files")
    cli.add_argument("--claude-md", action="store_true", help="create CLAUDE.md if absent")
    cli.add_argument("--update-agents", action="store_true", help="back up existing AGENTS.md to 90 Archive and update to shipped template")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD for AGENTS.md backup filename")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("project-archive", help="safely archive a project into 90 Archive and clean active/checkout pointers")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="explicit project slug in 10 Projects to archive")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD for the archive directory name")
    cli.add_argument("--dry-run", action="store_true", help="preview the archive plan without modifying any files")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("project-restore", help="list verified archived project snapshots or restore one into 10 Projects")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="project slug in 90 Archive/<slug> to inspect or restore")
    cli.add_argument("--snapshot", help="archived snapshot directory name (project-YYYY-MM-DD or project-YYYY-MM-DD-N)")
    cli.add_argument("--list", dest="list_snapshots", action="store_true", help="list verified archived snapshots without modifying files")
    cli.add_argument("--select", action="store_true", help="also set 99 System/ACTIVE_PROJECT to the restored project")
    cli.add_argument("--checkout", type=Path, help="optional local Git checkout outside the workspace to verify and re-register")
    cli.add_argument("--dry-run", action="store_true", help="preview the restore plan without modifying any files")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("review-handoff", help="record verified GitHub PR evidence into a project's HANDOFF.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("number", type=int)
    cli.add_argument("--repo", help="override owner/repository")
    cli.add_argument("--question", help="open review question to include in HANDOFF.md")

    cli = sub.add_parser("voice-handoff", help="idempotently record a voice-to-text handoff into TASKS.md and HANDOFF.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--id", dest="session_id", required=True, help="durable voice session ID (for example VH-YYYYMMDD-<hex>)")
    cli.add_argument("--decision", required=True, help="recorded spoken decision in plain text")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--owner", default="AIWA / Owner", help="task owner label")
    cli.add_argument("--status", default="Done", help="task status in TASKS.md")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--evidence", help="override evidence string")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser(
        "voice-lookup",
        help="look up a verified voice handoff by durable ID across active projects and 90 Archive",
    )
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug to scope lookup")
    cli.add_argument("--id", dest="session_id", required=True, help="durable voice session ID (for example VH-YYYYMMDD-<hex>)")
    cli.add_argument("--project", dest="projects", action="append", help="restrict lookup to selected project slug (repeatable)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-list", help="list and filter tasks in a project's TASKS.md without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--status", dest="statuses", action="append", help="filter by status bucket: open, in_progress, in_review, done, or other (repeatable)")
    cli.add_argument("--open-only", action="store_true", help="exclude done tasks (mutually exclusive with --status)")
    cli.add_argument("--owner", help="case-insensitive substring filter on task owner")
    cli.add_argument("--query", help="case-insensitive substring filter across task, evidence, and next action")
    cli.add_argument("--shareable", action="store_true", help="omit local filesystem references and credentialed URLs")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-add", help="idempotently add a task row to a project's TASKS.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--task", required=True, help="task description (single line)")
    cli.add_argument("--owner", required=True, help="task owner")
    cli.add_argument("--evidence", required=True, help="expected or recorded evidence of completion")
    cli.add_argument("--next-action", required=True, help="blocker or next action")
    cli.add_argument("--status", default="Open", help="task status (default: Open)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-update", help="update an existing task row in a project's TASKS.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--task", required=True, help="exact existing task description to update")
    cli.add_argument("--status", help="updated task status")
    cli.add_argument("--owner", help="updated task owner")
    cli.add_argument("--evidence", help="updated evidence of completion")
    cli.add_argument("--next-action", help="updated blocker or next action")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("report", help="generate an idempotent cross-project verification report")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", action="append", help="selected project slug when scoping report and milestone rollups (repeatable)")
    cli.add_argument("--scope", type=Path, help="verified local project classification mapping for scoped reporting and milestone rollups")
    cli.add_argument("--milestone", help="optional milestone name filter (requires --project and --scope)")
    cli.add_argument("--include-github", action="store_true", help="opt in to read-only GitHub PR queue checks")
    cli.add_argument("--write-inbox", action="store_true", help="write or update 00 Inbox/status-report-<date>.md")
    cli.add_argument("--output", type=Path, help="write or update a report file at this path")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-preview", help="verify and stage a static site preview build and record proof in DEPLOY.json")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--source", type=Path, required=True, help="built static site directory outside the synced workspace")
    cli.add_argument("--preview-dir", type=Path, help="optional local preview output directory outside the workspace")
    cli.add_argument("--preview-url", help="optional HTTPS preview URL without credentials")
    cli.add_argument("--verify-url", action="store_true", help="fetch and SHA-256 verify every manifest file at --preview-url")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA for traceability")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-promote", help="promote a static site build to production only after matching preview proof")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--source", type=Path, required=True, help="built static site directory matching the verified preview")
    cli.add_argument("--digest", required=True, help="expected 64-char SHA-256 build digest from deploy-preview")
    cli.add_argument("--prod-dir", type=Path, help="optional local production directory outside the workspace")
    cli.add_argument("--prod-url", help="optional HTTPS production URL without credentials")
    cli.add_argument("--verify-url", action="store_true", help="fetch and SHA-256 verify every manifest file at --prod-url")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA to cross-check against preview")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-status", help="inspect recorded static-site deployment state and optional promotion readiness")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", default=None, help="project slug (defaults to active or sole project)")
    cli.add_argument("--source", type=Path, help="optional built static site directory outside the workspace for promotion preflight")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA to cross-check with --source")
    cli.add_argument("--check-local", action="store_true", help="validate and hash recorded local preview/production target directories")
    cli.add_argument("--shareable", action="store_true", help="omit machine-local paths and recorded URLs from output")
    cli.add_argument("--require-promotion-ready", action="store_true", help="exit with status 1 unless --source passes promotion preflight")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-bundle", help="build a deterministic portable skills bundle with SHA-256 manifest")
    cli.add_argument("--skill-dir", dest="skill_dirs", action="append", type=Path, required=True, help="skill directory containing SKILL.md (repeatable)")
    cli.add_argument("--output", type=Path, required=True, help="destination directory for the portable bundle")
    cli.add_argument("--revision", default="unversioned", help="source revision label recorded in manifest.json")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-install", help="install or update a verified portable skills bundle locally with preview and conflict preservation")
    cli.add_argument("bundle", type=Path, help="portable skills bundle directory")
    cli.add_argument("target", type=Path, help="local installation directory")
    cli.add_argument("--dry-run", action="store_true", help="preview planned changes without writing")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-mirror", help="generate a deterministic single-file Markdown mirror of a verified skills bundle")
    cli.add_argument("bundle", type=Path, help="portable skills bundle directory")
    cli.add_argument("--output", type=Path, help="optional output path for the Markdown mirror")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-verify", help="verify a portable skills bundle or audit drift in an installed skills directory")
    cli.add_argument("--bundle", type=Path, help="portable skills bundle directory to verify or compare against")
    cli.add_argument("--installed", type=Path, help="local installed skills directory containing .aiwa-skills-state.json")
    cli.add_argument("--digest", help="expected 64-character lowercase SHA-256 bundleDigest")
    cli.add_argument("--revision", help="expected revision label")
    cli.add_argument("--allow-modified", action="store_true", help="treat user-modified managed files as passing when auditing --installed")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("release-manifest", help="write a deterministic SHA256SUMS manifest and optional OpenSSH signature for release archives")
    cli.add_argument("dist_dir", type=Path, help="directory containing release archives (.whl, .tar.gz, .tgz, .zip)")
    cli.add_argument("--signing-key", type=Path, help="optional OpenSSH private key path outside dist_dir for detached signing")
    cli.add_argument("--signer-identity", help="explicit principal identity required with --signing-key")
    cli.add_argument("--allowed-signers", type=Path, help="optional OpenSSH allowed_signers file outside dist_dir to verify the signature immediately")
    cli.add_argument("--namespace", default=release_dist.DEFAULT_NAMESPACE, help=f"OpenSSH signature namespace (default: {release_dist.DEFAULT_NAMESPACE})")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("release-verify", help="verify release archives against SHA256SUMS and an OpenSSH detached signature")
    cli.add_argument("dist_dir", type=Path, help="directory containing release archives, SHA256SUMS, and SHA256SUMS.ssig")
    cli.add_argument("--allowed-signers", type=Path, required=True, help="OpenSSH allowed_signers file outside dist_dir")
    cli.add_argument("--signer-identity", required=True, help="explicit principal identity expected to sign SHA256SUMS")
    cli.add_argument("--namespace", default=release_dist.DEFAULT_NAMESPACE, help=f"OpenSSH signature namespace (default: {release_dist.DEFAULT_NAMESPACE})")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("eval", help="run local-first multi-provider Meta-Eval (passive prod-eval, Golden Suite, drift, ROI)")
    cli.add_argument("eval_action", choices=["prod", "run", "drift", "recommend-router", "report"], help="Meta-Eval action")
    cli.add_argument("--eval-db", type=Path, default=aiwa_eval.DEFAULT_EVAL_DB, help="path to 0600 SQLite eval database")
    cli.add_argument("--workflows-db", type=Path, default=aiwa_eval.DEFAULT_WORKFLOWS_DB, help="optional workflows.db path for passive prod-eval")
    cli.add_argument("--tco-registry", type=Path, default=None, help="optional YAML subscription registry for ROI recommendations")
    cli.add_argument("--suite", type=Path, default=aiwa_eval.DEFAULT_STARTER_SUITE, help="Golden Suite JSON path")
    cli.add_argument("--providers", default="", help="comma-separated providers (default: auto-detect installed CLIs)")
    cli.add_argument("--categories", default="", help="comma-separated case categories to run")
    cli.add_argument("--budget", default="surplus-only", choices=["surplus-only", "local-only", "all"], help="FinOps budget mode (default: surplus-only)")
    cli.add_argument("--finops-json", type=Path, default=None, help="optional FinOps snapshot JSON file for surplus-only filtering")
    cli.add_argument("--local-model", default="qwen3:14b", help="local Ollama model name (default: qwen3:14b)")
    cli.add_argument("--step-timeout", type=int, default=120, help="per-case execution timeout in seconds")
    cli.add_argument("--drop-threshold", type=float, default=0.10, help="drift score drop threshold (default: 0.10)")
    cli.add_argument("--dry-run", action="store_true", help="dry-run Golden Suite without calling provider CLIs")
    cli.add_argument("--json", action="store_true", help="print JSON output (always JSON for machine readability)")

    args = parser.parse_args(argv)
    try:
        if args.command == "docs-read":
            if args.all_tabs and args.tab:
                raise ValueError("Pass either --tab or --all-tabs, not both.")
            if args.all_tabs:
                snapshot = integrations.document_tabs(args.document_id)
            else:
                snapshot = integrations.document_snapshot(args.document_id, tab_id=args.tab)
            print(json.dumps(snapshot, ensure_ascii=False))
            return 0
        if args.command == "docs-append":
            result = integrations.append_document(
                args.document_id, args.revision, sys.stdin.read(), tab_id=args.tab
            )
            print(json.dumps(result))
            return 0
        if args.command == "pr-status":
            if args.number < 1:
                raise ValueError("Use owner/repository and a positive PR number.")
            owner_repo_slug(args.repository)
            print(json.dumps(integrations.pull_request_report(args.repository, args.number), indent=2))
            return 0
        if args.command == "pr-queue":
            targets = collect_repository_targets(
                args.root.expanduser() if args.root else None, args.repo
            )
            queue = integrations.pull_request_queue(targets)
            print(json.dumps(queue, indent=2))
            return 0 if queue["complete"] else 1
        if args.command == "inbox-check":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            inbox = integrations.handoff_inbox(
                settings["repository"],
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
            )
            if args.pending_only:
                inbox = dict(
                    inbox,
                    handoffs=[item for item in inbox["handoffs"] if item["status"] != "completed"],
                )
            if args.json:
                print(json.dumps(inbox, indent=2, ensure_ascii=False))
            else:
                print(format_inbox_text(inbox))
            return 0
        if args.command == "inbox-lookup":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            lookup = integrations.handoff_lookup(
                settings["repository"],
                args.pr_number,
                args.head,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
            )
            if args.json:
                print(json.dumps(lookup, indent=2, ensure_ascii=False))
            else:
                print(format_handoff_lookup_text(lookup))
            return 0
        if args.command == "inbox-ack":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            ack = integrations.handoff_ack(
                settings["repository"],
                args.pr_number,
                args.head,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(ack, indent=2, ensure_ascii=False))
            elif ack["alreadyPresent"]:
                print(f"WP58 ACK already present on PR #{ack['number']}: {ack['comment']['url']}")
            elif ack["dryRun"]:
                print(f"WP58 ACK dry-run for PR #{ack['number']}: would post '{ack['receiptBody']}'")
            else:
                print(f"WP58 ACK posted and verified on PR #{ack['number']}: {ack['comment']['url']}")
            return 0
        if args.command == "inbox-result":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            res = integrations.handoff_result(
                settings["repository"],
                args.pr_number,
                args.head,
                args.result_sha,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
                allow_without_ack=args.allow_without_ack,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            elif res["alreadyPresent"]:
                print(f"WP58 RESULT already present on PR #{res['number']}: {res['comment']['url']}")
            elif res["dryRun"]:
                print(f"WP58 RESULT dry-run for PR #{res['number']}: would post '{res['receiptBody']}'")
            else:
                print(f"WP58 RESULT posted and verified on PR #{res['number']}: {res['comment']['url']}")
            return 0
        if args.command == "skills-bundle":
            manifest = skills_bundle.build_skills_bundle(
                [p.expanduser() for p in args.skill_dirs],
                args.output.expanduser(),
                revision=args.revision,
            )
            if args.json:
                print(json.dumps(manifest, indent=2, ensure_ascii=False))
            else:
                print(f"Skills bundle built: {manifest['bundleDigest']} ({len(manifest['files'])} file(s))")
            return 0
        if args.command == "skills-install":
            result = skills_bundle.install_skills_bundle(
                args.bundle.expanduser(),
                args.target.expanduser(),
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(
                    f"Skills install dry-run: install={len(result['installed'])} "
                    f"update={len(result['updatedFiles'])} unchanged={len(result['unchanged'])} "
                    f"preserved={len(result['preserved'])}"
                )
            elif result["updated"]:
                print(f"Skills bundle installed ({len(result['writtenFiles'])} file(s) written).")
            else:
                print("Skills installation already up to date.")
            return 0
        if args.command == "skills-mirror":
            meta, markdown = skills_bundle.render_skills_mirror(args.bundle.expanduser())
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(meta, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
            return 0
        if args.command == "skills-verify":
            if args.bundle is None and args.installed is None:
                raise ValueError(
                    "Pass --bundle to verify a portable skills bundle, --installed to audit a local installation, "
                    "or both to cross-check an installation against a bundle."
                )
            if args.allow_modified and args.installed is None:
                raise ValueError("--allow-modified requires --installed.")
            if args.installed is not None:
                result = skills_bundle.verify_installed_skills(
                    args.installed.expanduser(),
                    bundle_dir=args.bundle.expanduser() if args.bundle is not None else None,
                    expected_digest=args.digest,
                    expected_revision=args.revision,
                    allow_modified=args.allow_modified,
                )
                if args.json:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                elif result["verified"]:
                    print(
                        f"Installed skills verified: {result['bundleDigest']} "
                        f"(revision={result['revision']}, clean={len(result['clean'])}, "
                        f"modified={len(result['modified'])})"
                    )
                else:
                    print(
                        f"Installed skills drift detected: {result['bundleDigest']} "
                        f"(revision={result['revision']}, clean={len(result['clean'])}, "
                        f"modified={len(result['modified'])}, missing={len(result['missing'])}, "
                        f"unmanaged={len(result['unmanagedFiles'])})"
                    )
                return 0 if result["verified"] else 1
            result = skills_bundle.verify_skills_bundle_report(
                args.bundle.expanduser(),
                expected_digest=args.digest,
                expected_revision=args.revision,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Skills bundle verified: {result['bundleDigest']} "
                    f"(revision={result['revision']}, skills={result['skillCount']}, "
                    f"files={result['fileCount']})"
                )
            return 0
        if args.command == "release-manifest":
            result = release_dist.build_release_manifest(
                args.dist_dir.expanduser(),
                signing_key=args.signing_key.expanduser() if args.signing_key else None,
                signer_identity=args.signer_identity,
                allowed_signers=args.allowed_signers.expanduser() if args.allowed_signers else None,
                namespace=args.namespace,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["signed"]:
                print(
                    f"Signed release manifest ready: {result['manifestSha256']} "
                    f"({result['artifactCount']} artifact(s), signer={result['signerIdentity']})"
                )
            else:
                print(f"Release manifest written: {result['manifestSha256']} ({result['artifactCount']} artifact(s))")
            return 0
        if args.command == "release-verify":
            result = release_dist.verify_release_dist(
                args.dist_dir.expanduser(),
                allowed_signers=args.allowed_signers.expanduser(),
                signer_identity=args.signer_identity,
                namespace=args.namespace,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Verified signed release ({result['artifactCount']} artifact(s), "
                    f"signer={result['signerIdentity']}): {result['manifestSha256']}"
                )
            return 0
        if args.command == "eval":
            eval_db = args.eval_db.expanduser()
            wf_db = args.workflows_db.expanduser()
            tco_reg = args.tco_registry.expanduser() if args.tco_registry else None
            if args.eval_action == "prod":
                prod = aiwa_eval.compute_prod_eval(workflows_db=wf_db, tco_registry=tco_reg)
                out = {
                    "ok": True,
                    "prod_eval": prod,
                    "subscription_recommendations": aiwa_eval.recommend_subscriptions(prod),
                }
            elif args.eval_action == "run":
                finops_snap = None
                if args.finops_json is not None:
                    fp = args.finops_json.expanduser()
                    require_file(fp)
                    finops_snap = json.loads(fp.read_text(encoding="utf-8"))
                provs = [p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else None
                cats = [c.strip() for c in args.categories.split(",") if c.strip()] if args.categories else None
                harness = aiwa_eval.EvalHarness(
                    store=aiwa_eval.EvalStore(eval_db),
                    local_model=args.local_model,
                    step_timeout=args.step_timeout,
                )
                out = harness.run_suite(
                    suite_path=args.suite.expanduser(),
                    providers=provs,
                    categories=cats,
                    budget_mode=args.budget,
                    finops_snapshot=finops_snap,
                    dry_run=args.dry_run,
                )
            elif args.eval_action == "drift":
                alerts = aiwa_eval.EvalStore(eval_db).detect_drift(drop_threshold=args.drop_threshold)
                out = {"ok": True, "drop_threshold": args.drop_threshold, "drift_alerts": alerts}
            elif args.eval_action == "recommend-router":
                prod = aiwa_eval.compute_prod_eval(workflows_db=wf_db, tco_registry=tco_reg)
                active_scores = aiwa_eval.EvalStore(eval_db).latest_capability_scores()
                out = aiwa_eval.recommend_router_weights(prod, active_scores)
            else:
                out = aiwa_eval.build_eval_executive_report(
                    workflows_db=wf_db,
                    eval_db=eval_db,
                    tco_registry=tco_reg,
                )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        if args.command == "discover-drive":
            drives = discover_drive_paths(args.search_root.expanduser() if args.search_root else None)
            if args.json:
                print(json.dumps({"drives": drives}, indent=2))
            elif not drives:
                print("No local Google Drive for desktop folder detected.")
            else:
                for entry in drives:
                    if entry["accessible"]:
                        print(f"Drive path available: {entry['path']}")
                    else:
                        print(f"{entry['error']} Path: {entry['path']}", file=sys.stderr)
            return 0 if all(entry["accessible"] for entry in drives) else 1
        if args.command == "discover-sync":
            folders = workspace_ops.discover_sync_folders(
                search_root=args.search_root.expanduser() if args.search_root else None,
                providers=args.providers,
            )
            if args.json:
                print(json.dumps({"syncFolders": folders}, indent=2, ensure_ascii=False))
            elif not folders:
                print("No local synced folders detected.")
            else:
                for entry in folders:
                    if entry["accessible"]:
                        ws_note = f" (workspaces: {len(entry['workspaceCandidates'])})" if entry["workspaceCandidates"] else ""
                        print(f"[{entry['provider']}] available: {entry['path']}{ws_note}")
                    else:
                        print(f"[{entry['provider']}] {entry['error']} Path: {entry['path']}", file=sys.stderr)
            return 0 if all(entry["accessible"] for entry in folders) else 1
        if args.command == "preview-verify":
            preview_root = args.root.expanduser()
            result = workspace_ops.verify_project_preview(
                preview_root, args.project, workspace_ops.read_project_scope(args.scope.expanduser(), root=preview_root),
                args.build_dir.expanduser(),
            )
            print(json.dumps(result, indent=2) if args.json else f"Verified preview for {args.project}: {result['buildDigest']}")
            return 0
        if args.command == "doctor":
            if args.check_remote and not args.github and not (args.json or args.hints):
                raise ValueError("--check-remote requires --github.")
            if args.sync_providers and not args.sync_search_root and not (args.json or args.hints):
                raise ValueError("--sync-provider requires --sync-search-root.")
            report = doctor(
                args.root.expanduser() if args.root else None,
                args.workspace_parent.expanduser() if args.workspace_parent else None,
                require_git=args.require_git,
                discover_drive=args.discover_drive,
                drive_search_root=args.drive_search_root.expanduser() if args.drive_search_root else None,
                github=args.github,
                check_remote=args.check_remote,
                return_report=args.json,
                include_hints=args.hints,
                sync_search_root=args.sync_search_root.expanduser() if args.sync_search_root else None,
                sync_providers=args.sync_providers,
            )
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 0 if report["ok"] else 1
            return 0
        if args.command == "demo":
            result = run_demo(keep_dir=args.keep)
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else format_demo_text(result))
            return 0 if result["ok"] else 1
        root = args.root.expanduser()
        if args.command == "setup":
            setup(
                root,
                args.slug,
                args.github,
                args.checkout.expanduser() if args.checkout else None,
                claude_md=args.claude_md,
            )
            return 0
        if args.command == "init":
            init(root, claude_md=args.claude_md)
        elif args.command == "new":
            new_project(root, args.slug, args.github)
        elif args.command == "clone":
            clone_project(root, args.slug, args.destination.expanduser())
        elif args.command == "select":
            select_project(root, args.slug)
        elif args.command == "inbox-config":
            if args.show and (args.disable or args.dry_run):
                raise ValueError("Pass --show by itself without --disable or --dry-run.")
            result = configure_project_inbox(
                root,
                slug=args.slug,
                repo=args.repo,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
                dry_run=args.dry_run,
                disable=args.disable,
                show=args.show,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.show:
                if result["configured"]:
                    cfg = result["inbox"]
                    print(
                        f"Project inbox ({result['project']}): repo={cfg['repository']} "
                        f"sender={cfg['sender']} receiver={cfg['receiver']} "
                        f"receiverLogin={cfg['receiverLogin']} base={cfg['baseBranch']}"
                    )
                else:
                    print(f"Project inbox ({result['project']}): not configured (local-only)")
            elif args.dry_run:
                if not result["changes"]:
                    print(f"Project inbox ({result['project']}): no changes planned.")
                else:
                    print(f"Project inbox dry-run ({result['project']}):")
                    for change in result["changes"]:
                        print(f"- {change['field']}: {change['before']} -> {change['after']}")
            elif result["updated"]:
                state = "configured" if result["configured"] else "disabled"
                print(f"Project inbox {state}: {result['project']}")
            else:
                print(f"Project inbox unchanged: {result['project']}")
        elif args.command == "checkout-path":
            checkout_path(root, args.slug)
        elif args.command == "archive-handoff":
            archive_handoff(root, args.slug, args.date)
        elif args.command == "status":
            data = workspace_status(root)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_status_text(data))
            return 0 if data["checkOk"] else 1
        elif args.command == "summary":
            data = workspace_summary(root)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_summary_text(data))
        elif args.command == "milestones":
            rollup = workspace_ops.build_milestone_rollup(root, projects=args.projects, scope=workspace_ops.read_project_scope(args.scope.expanduser(), root=root), milestone_filter=args.milestone)
            print(json.dumps(rollup, indent=2, ensure_ascii=False) if args.json else workspace_ops.render_milestone_markdown(rollup), end="" if not args.json else "\n")
        elif args.command == "start":
            data = start_session(root, args.slug)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_start_text(data))
        elif args.command == "status-card":
            card, markdown = project_status_card(root, args.slug)
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(card, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "status-index":
            index_data, markdown = project_status_index(
                root,
                args.projects,
                observed_date=args.observed_at,
                stale_days=args.stale_days,
                card_base_url=args.card_base_url,
            )
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(index_data, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "note":
            if args.stdin and args.body is not None:
                raise ValueError("Pass either --body or --stdin, not both.")
            if not args.stdin and args.body is None:
                raise ValueError("Provide note content with --body or --stdin.")
            note_body = sys.stdin.read() if args.stdin else args.body
            result = create_note(
                root,
                args.slug,
                args.title,
                note_body,
                project=args.project,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Inbox note created: {result['path']}")
            else:
                print(f"Inbox note already exists: {result['path']}")
        elif args.command == "note-list":
            data = list_notes(root, project=args.project, limit=args.limit)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_note_list_text(data))
        elif args.command == "handoff":
            result = record_handoff(
                root,
                args.slug,
                result=args.result,
                evidence=args.evidence,
                next_action=args.next_action,
                decision=args.decision,
                blocker=args.blocker,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Handoff recorded: {result['handoff']}")
            else:
                print(f"Handoff already current: {result['handoff']}")
        elif args.command == "handoff-log":
            result = handoff_log(
                root,
                args.slug,
                since=args.since,
                until=args.until,
                query=args.query,
                blockers_only=args.blockers_only,
                include_snapshots=args.include_snapshots,
                limit=args.limit,
                shareable=args.shareable,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(format_handoff_log_text(result))
        elif args.command == "close":
            result = close_session(
                root,
                args.slug,
                result=args.result,
                evidence=args.evidence,
                next_action=args.next_action,
                decision=args.decision,
                blocker=args.blocker,
                task=args.task,
                task_status=args.task_status,
                task_owner=args.task_owner,
                task_evidence=args.task_evidence,
                task_next_action=args.task_next_action,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Session closed ({result['project']}): {result['handoffFile']}")
            else:
                print(f"Session already closed ({result['project']}): {result['handoffFile']}")
        elif args.command == "upgrade":
            result = upgrade_workspace(
                root,
                dry_run=args.dry_run,
                claude_md=args.claude_md,
                update_agents=args.update_agents,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(f"Upgrade dry-run: {len(result['plannedActions'])} action(s) planned.")
            elif result["updated"]:
                print(f"Workspace upgraded ({len(result['appliedActions'])} action(s)).")
            else:
                print("Workspace already up to date.")
        elif args.command == "project-archive":
            result = archive_project(
                root,
                args.slug,
                date_str=args.date,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(
                    f"Project archive dry-run ({result['project']}): "
                    f"{result['source']} -> {result['destination']} "
                    f"({result['fileCount']} file(s), clearActive={result['willClearActiveProject']}, "
                    f"removeCheckoutEntry={result['willRemoveCheckoutEntry']})"
                )
            else:
                print(f"Project archived ({result['project']}): {result['destination']}")
                if result["preservedCheckoutPath"]:
                    print(f"Local Git checkout preserved on disk: {result['preservedCheckoutPath']}")
        elif args.command == "project-restore":
            if args.list_snapshots:
                if args.snapshot is not None or args.select or args.checkout is not None or args.dry_run:
                    raise ValueError("Pass --list by itself (with optional --json).")
                listing = list_project_archives(root, args.slug)
                if args.json:
                    print(json.dumps(listing, indent=2, ensure_ascii=False))
                else:
                    print(format_project_archives_text(listing))
            else:
                result = restore_project(
                    root,
                    args.slug,
                    snapshot=args.snapshot,
                    select=args.select,
                    checkout=args.checkout.expanduser() if args.checkout else None,
                    dry_run=args.dry_run,
                )
                if args.json:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                elif args.dry_run:
                    print(
                        f"Project restore dry-run ({result['project']}): "
                        f"{result['source']} -> {result['destination']} "
                        f"({result['fileCount']} file(s), selectActive={result['willSelectActiveProject']}, "
                        f"registerCheckout={result['willRegisterCheckout']})"
                    )
                else:
                    print(f"Project restored ({result['project']}): {result['destination']}")
                    if result["checkoutPath"]:
                        print(f"Local Git checkout registered: {result['checkoutPath']}")
        elif args.command == "review-handoff":
            result = review_handoff(root, args.slug, args.number, args.repo, args.question)
            print(json.dumps(result, indent=2))
        elif args.command == "voice-handoff":
            result = voice_handoff(
                root,
                args.slug,
                args.session_id,
                args.decision,
                args.next_action,
                date_str=args.date,
                owner=args.owner,
                status=args.status,
                blocker=args.blocker,
                evidence=args.evidence,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Voice handoff recorded: {result['sessionId']} ({result['project']})")
            else:
                print(f"Voice handoff already recorded: {result['sessionId']} ({result['project']})")
        elif args.command == "voice-lookup":
            result = voice_lookup(
                root,
                args.session_id,
                slug=args.slug,
                projects=args.projects,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["found"]:
                print(format_voice_lookup_text(result))
            else:
                print(format_voice_lookup_text(result), file=sys.stderr)
            return 0 if result["found"] else 1
        elif args.command == "task-list":
            result = task_list(
                root,
                args.slug,
                statuses=args.statuses,
                open_only=args.open_only,
                owner=args.owner,
                query=args.query,
                shareable=args.shareable,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(format_task_list_text(result))
        elif args.command == "task-add":
            result = task_add(
                root,
                args.slug,
                task=args.task,
                owner=args.owner,
                evidence=args.evidence,
                next_action=args.next_action,
                status=args.status,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Task added: {result['item']['task']} ({result['project']})")
            else:
                print(f"Task already recorded: {result['item']['task']} ({result['project']})")
        elif args.command == "task-update":
            result = task_update(
                root,
                args.slug,
                task=args.task,
                status=args.status,
                owner=args.owner,
                evidence=args.evidence,
                next_action=args.next_action,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Task updated: {result['item']['task']} ({result['project']})")
            else:
                print(f"Task unchanged: {result['item']['task']} ({result['project']})")
        elif args.command == "report":
            report_data, markdown = scheduled_report(
                root,
                include_github=args.include_github,
                write_inbox=args.write_inbox,
                output_path=args.output.expanduser() if args.output else None,
                date_str=args.date,
                projects=args.projects,
                scope_path=args.scope.expanduser() if args.scope else None,
                milestone=args.milestone,
            )
            if args.json:
                print(json.dumps(report_data, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "deploy-preview":
            result = deploy_preview(
                root,
                args.slug,
                args.source.expanduser(),
                preview_dir=args.preview_dir.expanduser() if args.preview_dir else None,
                preview_url=args.preview_url,
                verify_url=args.verify_url,
                commit_sha=args.commit,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Static preview verified: {result['buildDigest']} ({result['project']})")
        elif args.command == "deploy-promote":
            result = deploy_promote(
                root,
                args.slug,
                args.source.expanduser(),
                args.digest,
                prod_dir=args.prod_dir.expanduser() if args.prod_dir else None,
                prod_url=args.prod_url,
                verify_url=args.verify_url,
                commit_sha=args.commit,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Static production promoted: {result['buildDigest']} ({result['project']})")
        elif args.command == "deploy-status":
            result = deploy_status(
                root,
                args.slug,
                source_dir=args.source.expanduser() if args.source else None,
                commit_sha=args.commit,
                check_local=args.check_local,
                shareable=args.shareable,
                require_promotion_ready=args.require_promotion_ready,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(deploy.format_deploy_status_text(result))
            return 0 if result["ok"] else 1
        else:
            check(root)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"AIWorkspace: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
