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

try:
    import aiwa_eval
except ImportError:
    aiwa_eval = None
from . import deploy
from . import integrations
from . import markdown_docs
from . import release_dist
from . import status_cards
from . import skills_bundle
from . import workspace_ops

VERSION = "1.5.7"
PROJECT_SCHEMA_VERSION = 1
CHECKOUTS_SCHEMA_VERSION = 1


def _resolve_templates_dir():
    base = Path(__file__).resolve().parent.parent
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
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    else:
        if path.exists():
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(tmp_path, path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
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
        write_verified_text(root / name / ".gitkeep", "")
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


@contextmanager
def project_write_lock(root, slug):
    """Cross-platform per-project exclusive advisory lock stored outside the synced workspace."""
    resolved_root = Path(root).resolve()
    key = hashlib.sha256(f"{resolved_root.as_posix()}::{slug}".encode("utf-8")).hexdigest()[:24]
    uid = str(os.getuid()) if hasattr(os, "getuid") else "user"
    lock_dir = Path(tempfile.gettempdir()) / f"aiwa-locks-{uid}"
    lock_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(lock_dir, 0o700)
        except OSError:
            pass
    lock_path = lock_dir / f"proj-{key}.lock"
    if lock_path.is_symlink():
        raise ValueError(f"Invalid project lock path: {lock_path}")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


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
    if raw:
        return Path(raw)
    # Fallback: local-only Git checkout recorded in project.json by `aiwa adopt`
    project_dir = Path(root) / "10 Projects" / slug
    config_file = project_dir / "project.json"
    if config_file.is_file() and not config_file.is_symlink():
        try:
            cfg = read_project_config(project_dir, expected_slug=slug)
            local_repo = cfg.get("adoptedLocalRepo")
            if isinstance(local_repo, str) and local_repo.strip():
                cand = Path(local_repo).expanduser()
                if cand.is_dir() and not cand.is_symlink():
                    if not cand.resolve().is_relative_to(Path(root).resolve()):
                        return cand.resolve()
        except Exception:
            pass
    return None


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


def get_git_root_commits(destination):
    """Return sorted 40-char root commit SHAs for a Git checkout, or [] if unavailable/unborn."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(destination), "rev-list", "--max-parents=0", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    roots = sorted({ln.strip() for ln in proc.stdout.splitlines() if len(ln.strip()) == 40})
    return roots


def is_shallow_git_repo(checkout_path):
    """Return True if checkout_path is a shallow Git repository."""
    if not shutil.which("git"):
        return False
    p = Path(checkout_path)
    if not p.is_dir() or p.is_symlink():
        return False
    try:
        proc = subprocess.run(
            ["git", "-C", str(p), "rev-parse", "--is-shallow-repository"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def get_git_head_sha(checkout_path):
    """Return full 40-hex HEAD commit SHA for checkout_path, or None."""
    if not shutil.which("git"):
        return None
    p = Path(checkout_path)
    if not p.is_dir() or p.is_symlink():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(p), "rev-parse", "--verify", "HEAD^{commit}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        sha = proc.stdout.strip()
        if proc.returncode == 0 and len(sha) == 40:
            return sha
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _git_has_commit(checkout_path, sha):
    """Return True if commit SHA (short or full hex) exists in checkout_path's Git object database."""
    if not sha or not shutil.which("git"):
        return False
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", str(sha)):
        return False
    try:
        proc = subprocess.run(
            ["git", "-C", str(checkout_path), "cat-file", "-e", f"{sha}^{{commit}}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _extract_known_project_commits(project_dir, cfg=None):
    """Extract previously observed Git commit SHAs from project.json and HANDOFF.md for continuity checks."""
    commits = []
    if isinstance(cfg, dict):
        anchor = cfg.get("repoAnchorCommit")
        if isinstance(anchor, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", anchor.strip()):
            commits.append(anchor.strip())
        fp = cfg.get("lastCloseCheckoutFingerprint")
        if isinstance(fp, str) and fp.startswith("clean:"):
            cand = fp.split(":", 1)[1].strip()
            if re.fullmatch(r"[0-9a-fA-F]{7,40}", cand):
                commits.append(cand)
    handoff_file = Path(project_dir) / "HANDOFF.md"
    if handoff_file.is_file() and not handoff_file.is_symlink():
        try:
            text = handoff_file.read_text(encoding="utf-8")
            for m in re.finditer(r"\bhead=([0-9a-fA-F]{7,40})\b", text):
                commits.append(m.group(1))
        except OSError:
            pass
    # Deduplicate preserving order
    seen = set()
    out = []
    for c in commits:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def check_checkout_identity(project_dir, checkout_path, *, reference_checkout=None):
    """Verify that checkout_path belongs to the same Git repository history recorded in project.json.

    Handles full clones, deepened shallow clones (`git fetch --unshallow`), and shallow clones
    sharing a verified commit with the recorded project identity.
    Returns (ok, reason, current_roots).
    """
    current_roots = get_git_root_commits(checkout_path)
    config_file = Path(project_dir) / "project.json"
    if not config_file.is_file() or config_file.is_symlink():
        return True, "no_config", current_roots
    try:
        cfg = read_project_config(Path(project_dir))
    except Exception:
        return True, "unreadable_config", current_roots
    saved_roots = cfg.get("repoRootCommits")
    known_commits = _extract_known_project_commits(project_dir, cfg)
    if reference_checkout is not None:
        ref_head = get_git_head_sha(reference_checkout)
        if ref_head and ref_head not in known_commits:
            known_commits.append(ref_head)

    if not isinstance(saved_roots, list) or not saved_roots:
        # Legacy project (e.g. 1.5.2) without repoRootCommits: still verify against prior known commits if present
        if not current_roots:
            return False, "unborn_or_not_git", current_roots
        if known_commits and not any(_git_has_commit(checkout_path, sha) for sha in known_commits):
            return False, "unrelated_git_history", current_roots
        return True, "unrecorded", current_roots

    if not current_roots:
        return False, "unborn_or_not_git", current_roots
    if set(saved_roots) & set(current_roots):
        return True, "compatible", current_roots
    # Shallow -> full (`git fetch --unshallow`): previously recorded shallow root commit is now an ancestor/commit in repo
    if any(_git_has_commit(checkout_path, sha) for sha in saved_roots):
        return True, "compatible_deepened", current_roots
    # Full -> shallow clone of the exact same repo (same HEAD / known commit present in shallow history)
    if is_shallow_git_repo(checkout_path):
        cand_head = get_git_head_sha(checkout_path)
        if any(_git_has_commit(checkout_path, sha) for sha in known_commits):
            return True, "compatible_shallow", current_roots
        if reference_checkout is not None and cand_head and _git_has_commit(reference_checkout, cand_head):
            return True, "compatible_shallow", current_roots
    return False, "unrelated_git_history", current_roots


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
        def _norm_git_url(url: str) -> str:
            u = url.strip().rstrip("/")
            if u.endswith(".git"):
                u = u[:-4]
            return u
        origins = remote.stdout.splitlines()
        if remote.returncode or len(origins) != 1 or _norm_git_url(origins[0]) != _norm_git_url(expected_github):
            return False
    return True


def _persist_checkout_root_commits(project_dir, checkout_path):
    """Persist Git root commit SHAs, shallow flag, and anchor HEAD into project.json when binding/cloning a checkout."""
    roots = get_git_root_commits(checkout_path)
    if not roots:
        return
    config_file = Path(project_dir) / "project.json"
    if not config_file.is_file() or config_file.is_symlink():
        return
    try:
        existing_cfg = read_project_config(Path(project_dir))
    except Exception:
        return
    shallow = is_shallow_git_repo(checkout_path)
    anchor = get_git_head_sha(checkout_path)
    if (
        existing_cfg.get("repoRootCommits") == roots
        and existing_cfg.get("repoIsShallow") == shallow
        and (not anchor or existing_cfg.get("repoAnchorCommit") == anchor)
    ):
        return
    updated_cfg = dict(existing_cfg)
    updated_cfg["repoRootCommits"] = roots
    updated_cfg["repoIsShallow"] = shallow
    if anchor:
        updated_cfg["repoAnchorCommit"] = anchor
    slug = updated_cfg.get("slug") or Path(project_dir).name
    write_verified_text(
        config_file,
        format_project_config(
            slug,
            updated_cfg.get("repository"),
            inbox=updated_cfg.get("inbox"),
            existing=updated_cfg,
        ),
        overwrite=True,
    )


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
    ok_id, reason_id, _roots = check_checkout_identity(project, destination)
    if not ok_id:
        raise ValueError(
            f"Cloned repository at {destination} failed Git identity check ({reason_id}) for project '{slug}'. "
            "Existing checkout binding and repoRootCommits were preserved. "
            f"Use 'aiwa checkout-rebind {root} {slug} {destination} --force' only if intentionally replacing the repository."
        )
    record_checkout(root, slug, destination)
    _persist_checkout_root_commits(project, destination)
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
        tasks_text = (project / "TASKS.md").read_text(encoding="utf-8")
        if not markdown_docs.has_valid_or_legacy_task_table(tasks_text):
            raise ValueError(
                f"Missing valid task table (header + separator row) in {project / 'TASKS.md'}. "
                f"Run 'aiwa upgrade {root} --dry-run' to preview automatic recovery."
            )
        malformed = markdown_docs.find_malformed_task_rows(tasks_text)
        if malformed:
            details = ", ".join(f"line {ln} ({cols} cols)" for ln, cols in malformed[:3])
            raise ValueError(
                f"Malformed task table row(s) in {project / 'TASKS.md'} (expected 5 columns): {details}. "
                f"Run 'aiwa upgrade {root} --dry-run' to preview automatic recovery."
            )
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


# Register module under 'aiworkspace' even when executed as __main__
sys.modules.setdefault("aiworkspace", sys.modules[__name__])

from .aiwa_archive_ops import (  # noqa: E402
    _PROJECT_SNAPSHOT_NAME_RE,
    _HANDOFF_SNAPSHOT_NAME_RE,
    _HANDOFF_NUMERIC_CANDIDATE_RE,
    parse_handoff,
    parse_tasks,
    _write_handoff_archive,
    archive_handoff,
    _snapshot_project_tree,
    _next_project_archive_destination,
    _inspect_checkout_for_removal,
    archive_project,
    _parse_project_archive_name,
    _parse_handoff_archive_name,
    _verify_archive_subtree,
    _collect_handoff_archives,
    _validate_workspace_for_restore,
    _inspect_project_snapshot,
    _collect_project_archive_snapshots,
    _inspect_checkout_for_registration,
    list_project_archives,
    format_project_archives_text,
    restore_project,
)
from .aiwa_doctor_ops import (  # noqa: E402
    _probe_drive_candidate,
    discover_drive_paths,
    check_github_remote,
    _inspect_deploy_stage,
    _summarize_deploy_status,
    _doctor_repair_hints,
    doctor,
    setup,
)
from .aiwa_project_ops import (  # noqa: E402
    collect_repository_targets,
    workspace_summary,
    format_inbox_text,
    format_handoff_lookup_text,
    resolve_inbox_settings,
    configure_project_inbox,
    resolve_inbox_repository,
    format_summary_text,
    resolve_target_project,
    _select_target_project,
    project_status_card,
    project_status_index,
    start_session,
    format_start_text,
    create_note,
    list_notes,
    format_note_list_text,
    workspace_status,
    format_status_text,
    run_demo,
    format_demo_text,
)
from .aiwa_deploy_ops import (  # noqa: E402
    _check_archive_dir_ready,
    _write_deploy_handoff,
    _deliver_deploy_stage,
    deploy_preview,
    deploy_promote,
    deploy_status,
)
from .aiwa_session_ops import (  # noqa: E402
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
from .aiwa_voice_reports import (  # noqa: E402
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
from .aiwa_adopt_ops import (  # noqa: E402
    adopt_repository,
    format_adopt_text,
    format_rebind_text,
    rebind_project_checkout,
    inspect_existing_repo,
)
from .aiwa_cli_main import (  # noqa: E402
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())
