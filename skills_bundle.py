"""Portable skills bundle builder, verifier, local installer, and single-file Markdown mirror (DEV-15..DEV-17)."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import unicodedata

BUNDLE_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
STATE_FILENAME = ".aiwa-skills-state.json"
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_STATE_BYTES = 4 * 1024 * 1024
MAX_SKILL_FILE_BYTES = 64 * 1024 * 1024
SKILL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", re.ASCII)
SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
FORBIDDEN_NAMES = frozenset({".git", ".hg", ".svn", ".env"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx")


def _raise_walk_error(error):
    raise ValueError(f"Cannot traverse skill directory: {error}") from None


def _check_path_ancestors(path, *, label="Selected path"):
    candidate = Path(path)
    raw = candidate if candidate.is_absolute() else (Path.cwd() / candidate)
    for parent in (candidate, *candidate.absolute().parents):
        if parent.is_symlink():
            raise ValueError(f"{label} must not pass through a symlink: {parent}")
    if raw.parts:
        accum = Path(raw.parts[0])
        if accum.is_symlink():
            raise ValueError(f"{label} must not pass through a symlink: {accum}")
        for part in raw.parts[1:]:
            accum = accum / part
            if accum.is_symlink():
                raise ValueError(f"{label} must not pass through a symlink: {accum}")


def _open_regular_file_nofollow(path, label):
    _check_path_ancestors(path, label=label)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(path, flags)
    except OSError:
        raise ValueError(f"Expected a regular {label}: {path}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Expected a regular {label}: {path}")
        return os.fdopen(fd, "rb"), st.st_size
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _read_regular_file_bytes(path, *, label, max_bytes=None):
    handle, size = _open_regular_file_nofollow(path, label)
    with handle:
        if max_bytes is not None:
            if size <= 0 or size > max_bytes:
                raise ValueError(f"{label} must be non-empty and at most {max_bytes} bytes: {path}")
            data = handle.read(max_bytes + 1)
            if not data or len(data) > max_bytes:
                raise ValueError(f"{label} must be non-empty and at most {max_bytes} bytes: {path}")
            return data
        if size < 0 or size > MAX_SKILL_FILE_BYTES:
            raise ValueError(f"{label} exceeds maximum size ({MAX_SKILL_FILE_BYTES} bytes): {path}")
        data = handle.read(MAX_SKILL_FILE_BYTES + 1)
        if len(data) > MAX_SKILL_FILE_BYTES:
            raise ValueError(f"{label} exceeds maximum size ({MAX_SKILL_FILE_BYTES} bytes): {path}")
        return data


def _unique_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r} is not permitted.")
        result[key] = value
    return result


def _read_json_file_nofollow(path, *, max_bytes, label, invalid_json_message):
    raw_bytes = _read_regular_file_bytes(path, label=label, max_bytes=max_bytes)
    try:
        text = raw_bytes.decode("utf-8")
        return json.loads(text, object_pairs_hook=_unique_json_keys)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError(invalid_json_message) from None


def _sha256_file(path):
    handle, size = _open_regular_file_nofollow(path, "skill file")
    digest = hashlib.sha256()
    read_size = 0
    with handle:
        if size < 0 or size > MAX_SKILL_FILE_BYTES:
            raise ValueError(f"skill file exceeds maximum size ({MAX_SKILL_FILE_BYTES} bytes): {path}")
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            read_size += len(chunk)
            if read_size > MAX_SKILL_FILE_BYTES:
                raise ValueError(f"skill file exceeds maximum size ({MAX_SKILL_FILE_BYTES} bytes): {path}")
            digest.update(chunk)
    return digest.hexdigest(), read_size


def _compute_bundle_digest(files_map):
    overall = hashlib.sha256()
    for rel in sorted(files_map):
        meta = files_map[rel]
        overall.update(f"{rel}\0{meta['bytes']}\0{meta['sha256']}\n".encode("utf-8"))
    return overall.hexdigest()


def _validate_sha256(value, *, label="SHA-256 digest"):
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError(f"Use a 64-character lowercase hexadecimal {label}.")
    return value


def _validate_revision(revision):
    if not isinstance(revision, str) or not revision.strip():
        raise ValueError("Supply a non-empty --revision label.")
    if any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in revision):
        raise ValueError("Use single-line plain text without control characters for --revision.")
    return revision.strip()


def _check_forbidden(name, rel):
    lowered = name.lower()
    if lowered in FORBIDDEN_NAMES or lowered.startswith(".env."):
        raise ValueError(f"Refusing to bundle sensitive or VCS path: {rel}")
    if any(lowered.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        raise ValueError(f"Refusing to bundle key or credential file: {rel}")


def _validate_rel_posix_path(rel):
    if (
        not isinstance(rel, str)
        or not rel
        or rel.startswith("/")
        or rel.endswith("/")
        or "//" in rel
        or "\\" in rel
        or any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in rel)
    ):
        raise ValueError(f"Invalid relative bundle path: {rel!r}")
    pure = PurePosixPath(rel)
    parts = pure.parts
    if len(parts) < 2 or any(part in ("", ".", "..") for part in parts) or pure.as_posix() != rel:
        raise ValueError(f"Invalid relative bundle path: {rel!r}")
    if not SKILL_NAME_RE.fullmatch(parts[0]):
        raise ValueError(f"Invalid skill directory name in manifest: {parts[0]!r}")
    for part in parts:
        _check_forbidden(part, rel)
    return parts


def _paths_overlap(a, b):
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


@contextmanager
def _directory_lock(dir_path):
    _check_path_ancestors(dir_path, label="Locked directory")
    if dir_path.is_symlink() or not dir_path.is_dir():
        raise ValueError(f"Expected a real directory: {dir_path}")
    if os.name == "posix":
        import fcntl

        fd = os.open(dir_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
    else:
        from aiworkspace import checkout_registry_lock

        resolved = dir_path.resolve()
        with checkout_registry_lock(resolved.parent / f".{resolved.name}.aiwa-skills.lock"):
            yield


def _write_atomic_bytes(dest, data):
    if dest.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {dest}")
    if dest.parent.is_symlink() or not dest.parent.is_dir():
        raise ValueError(f"Destination parent must be a real directory: {dest.parent}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, 0o644)
        if dest.is_symlink():
            raise ValueError(f"Refusing to overwrite a symlink: {dest}")
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    actual_bytes = _read_regular_file_bytes(dest, label="written file")
    if actual_bytes != data:
        raise ValueError(f"Readback verification failed: {dest}")


def build_skills_bundle(skill_dirs, output_dir, revision="unversioned"):
    """Build a deterministic portable skills bundle from selected SKILL.md directories."""
    output_dir = Path(output_dir)
    if not skill_dirs:
        raise ValueError("Pass at least one --skill-dir containing SKILL.md.")
    clean_revision = _validate_revision(revision)
    _check_path_ancestors(output_dir, label="Bundle output directory")
    if output_dir.parent.is_symlink() or not output_dir.parent.is_dir():
        raise ValueError(f"Bundle output parent must be a real directory: {output_dir.parent}")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"Bundle output exists and is not a directory: {output_dir}")

    collected = {}  # rel_posix -> (src_path, sha256, size)
    seen_rel_ci = set()
    skill_records = []
    seen_skills = set()
    seen_skills_ci = set()

    for raw_dir in sorted((Path(d) for d in skill_dirs), key=lambda p: (p.name, str(p))):
        _check_path_ancestors(raw_dir, label="Skill directory")
        if raw_dir.is_symlink() or not raw_dir.is_dir():
            raise ValueError(f"Expected a real skill directory: {raw_dir}")
        if _paths_overlap(raw_dir, output_dir):
            raise ValueError(f"Bundle output directory must not overlap skill directory: {raw_dir}")
        skill_name = raw_dir.name
        if not SKILL_NAME_RE.fullmatch(skill_name):
            raise ValueError(f"Invalid skill directory name: {skill_name}")
        _check_forbidden(skill_name, skill_name)
        if skill_name in seen_skills:
            raise ValueError(f"Duplicate skill directory name: {skill_name}")
        if skill_name.lower() in seen_skills_ci:
            raise ValueError(f"Case-colliding skill directory name: {skill_name}")
        seen_skills.add(skill_name)
        seen_skills_ci.add(skill_name.lower())

        skill_md = raw_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            raise ValueError(f"Skill directory must contain a regular SKILL.md: {raw_dir}")

        skill_files = []
        for dirpath, dirnames, filenames in os.walk(raw_dir, topdown=True, followlinks=False, onerror=_raise_walk_error):
            current = Path(dirpath)
            dirnames.sort()
            filenames.sort()
            for dname in dirnames:
                dpath = current / dname
                rel = f"{skill_name}/{dpath.relative_to(raw_dir).as_posix()}"
                if dpath.is_symlink():
                    raise ValueError(f"Refusing to bundle symlink inside skill directory: {rel}")
                _check_forbidden(dname, rel)
            for fname in filenames:
                fpath = current / fname
                rel = f"{skill_name}/{fpath.relative_to(raw_dir).as_posix()}"
                if fpath.is_symlink() or not fpath.is_file():
                    raise ValueError(f"Refusing to bundle non-regular file or symlink: {rel}")
                _validate_rel_posix_path(rel)
                if rel.lower() in seen_rel_ci:
                    raise ValueError(f"Case-colliding relative path inside skill bundle: {rel}")
                seen_rel_ci.add(rel.lower())
                digest, size = _sha256_file(fpath)
                collected[rel] = (fpath, digest, size)
                skill_files.append(rel)

        skill_records.append({
            "name": skill_name,
            "entry": f"{skill_name}/SKILL.md",
            "files": sorted(skill_files),
        })

    files_manifest = {
        rel: {"sha256": meta[1], "bytes": meta[2]}
        for rel, meta in sorted(collected.items())
    }
    bundle_digest = _compute_bundle_digest(files_manifest)
    manifest = {
        "schemaVersion": BUNDLE_SCHEMA_VERSION,
        "revision": clean_revision,
        "bundleDigest": bundle_digest,
        "skills": sorted(skill_records, key=lambda item: item["name"]),
        "files": files_manifest,
    }
    manifest_text = json.dumps(manifest, indent=2) + "\n"

    with _directory_lock(output_dir.parent):
        stage_dir = Path(tempfile.mkdtemp(prefix=".aiwa-bundle-stage-", dir=output_dir.parent))
        backup_parent = None
        try:
            files_root = stage_dir / "files"
            files_root.mkdir()
            for rel, (src_path, expected_sha, expected_size) in sorted(collected.items()):
                dest = files_root / PurePosixPath(rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                data = _read_regular_file_bytes(src_path, label="skill file")
                _write_atomic_bytes(dest, data)
                actual_sha, actual_size = _sha256_file(dest)
                if actual_sha != expected_sha or actual_size != expected_size:
                    raise ValueError(f"Staged bundle readback mismatch for {rel}")
            _write_atomic_bytes(stage_dir / "manifest.json", manifest_text.encode("utf-8"))
            verify_skills_bundle(stage_dir)

            if output_dir.is_symlink():
                raise ValueError(f"Bundle output directory cannot be a symlink: {output_dir}")
            if output_dir.exists():
                if not output_dir.is_dir():
                    raise ValueError(f"Bundle output exists and is not a directory: {output_dir}")
                entries = {entry.name for entry in output_dir.iterdir()}
                if entries:
                    if entries != {"manifest.json", "files"}:
                        raise ValueError("Bundle output contains unmanaged entries.")
                    verify_skills_bundle(output_dir)
                backup_parent = Path(tempfile.mkdtemp(prefix=".aiwa-bundle-backup-", dir=output_dir.parent))
                output_dir.rename(backup_parent / "previous")
            try:
                stage_dir.rename(output_dir)
                stage_dir = None
            except Exception:
                if backup_parent is not None and (backup_parent / "previous").exists():
                    (backup_parent / "previous").rename(output_dir)
                    shutil.rmtree(backup_parent, ignore_errors=True)
                raise
            if backup_parent is not None and backup_parent.exists():
                shutil.rmtree(backup_parent)
        finally:
            if stage_dir is not None and stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)

    return verify_skills_bundle(output_dir)


def _ensure_no_symlink_components(base_dir, rel_posix, *, label="install target"):
    current = base_dir
    parts = PurePosixPath(rel_posix).parts
    for idx, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing to traverse symlink in {label}: {current}")
        if idx < len(parts) - 1 and current.exists() and not current.is_dir():
            raise ValueError(f"Destination parent is not a directory: {current}")


def verify_skills_bundle(bundle_dir):
    """Verify manifest schema, every file's SHA-256 and size, and overall bundleDigest."""
    bundle_dir = Path(bundle_dir)
    _check_path_ancestors(bundle_dir, label="Bundle directory")
    if bundle_dir.is_symlink() or not bundle_dir.is_dir():
        raise ValueError(f"Expected a real bundle directory: {bundle_dir}")
    manifest_file = bundle_dir / "manifest.json"
    files_root = bundle_dir / "files"
    if manifest_file.is_symlink() or not manifest_file.is_file():
        raise ValueError(f"Missing bundle manifest.json: {manifest_file}")
    if files_root.is_symlink() or not files_root.is_dir():
        raise ValueError(f"Missing bundle files directory: {files_root}")
    extra_top = sorted(entry.name for entry in bundle_dir.iterdir() if entry.name not in {"manifest.json", "files"})
    if extra_top:
        raise ValueError(f"Unlisted top-level entry in skills bundle directory: {extra_top[0]}")

    manifest = _read_json_file_nofollow(
        manifest_file,
        max_bytes=MAX_MANIFEST_BYTES,
        label="bundle manifest.json",
        invalid_json_message=f"Invalid JSON in bundle manifest: {manifest_file}",
    )

    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != BUNDLE_SCHEMA_VERSION:
        raise ValueError("Unsupported skills bundle manifest schemaVersion.")
    if set(manifest.keys()) != {"schemaVersion", "revision", "bundleDigest", "skills", "files"}:
        raise ValueError("Unsupported fields in skills bundle manifest.")
    _validate_revision(manifest.get("revision"))
    expected_bundle_digest = manifest.get("bundleDigest")
    if not isinstance(expected_bundle_digest, str) or not SHA256_RE.fullmatch(expected_bundle_digest):
        raise ValueError("Invalid bundleDigest in skills bundle manifest.")
    files_map = manifest.get("files")
    if not isinstance(files_map, dict) or not files_map:
        raise ValueError("Skills bundle manifest must include a non-empty files map.")

    skills_list = manifest.get("skills")
    if not isinstance(skills_list, list) or not skills_list:
        raise ValueError("Skills bundle manifest must include a non-empty skills list.")
    seen_skills = set()
    seen_skills_ci = set()
    skills_files_union = set()
    for skill in skills_list:
        if not isinstance(skill, dict) or set(skill.keys()) != {"name", "entry", "files"}:
            raise ValueError("Invalid skill entry in skills bundle manifest.")
        sname = skill.get("name")
        if not isinstance(sname, str) or not SKILL_NAME_RE.fullmatch(sname):
            raise ValueError(f"Invalid skill name in skills bundle manifest: {sname!r}")
        _check_forbidden(sname, sname)
        if sname in seen_skills:
            raise ValueError(f"Duplicate skill entry in skills bundle manifest: {sname}")
        if sname.lower() in seen_skills_ci:
            raise ValueError(f"Case-colliding skill entry in skills bundle manifest: {sname}")
        seen_skills.add(sname)
        seen_skills_ci.add(sname.lower())
        expected_entry = f"{sname}/SKILL.md"
        if skill.get("entry") != expected_entry or expected_entry not in files_map:
            raise ValueError(f"Skill entry must match {expected_entry} in bundle manifest.")
        sfiles = skill.get("files")
        if not isinstance(sfiles, list) or not sfiles or any(not isinstance(item, str) for item in sfiles):
            raise ValueError(f"Skill {sname} must list its files in bundle manifest.")
        if len(sfiles) != len(set(sfiles)):
            raise ValueError(f"Duplicate file path in manifest skills record for {sname}.")
        prefix = f"{sname}/"
        for rel in sfiles:
            if not rel.startswith(prefix) or rel not in files_map:
                raise ValueError(f"Invalid or unlisted file {rel!r} in manifest skills record for {sname}.")
        if expected_entry not in sfiles:
            raise ValueError(f"Skill {sname} manifest files list must include {expected_entry}.")
        skills_files_union.update(sfiles)
    if skills_files_union != set(files_map):
        raise ValueError("Skills bundle manifest skills list does not match files map.")

    seen_rel_ci = set()
    for rel, meta in sorted(files_map.items()):
        _validate_rel_posix_path(rel)
        if rel.lower() in seen_rel_ci:
            raise ValueError(f"Case-colliding file path in skills bundle manifest: {rel}")
        seen_rel_ci.add(rel.lower())
        if not isinstance(meta, dict) or set(meta.keys()) != {"sha256", "bytes"}:
            raise ValueError(f"Invalid file metadata in bundle manifest for {rel}")
        expected_sha = meta.get("sha256")
        expected_bytes = meta.get("bytes")
        if not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha):
            raise ValueError(f"Invalid SHA-256 in bundle manifest for {rel}")
        if type(expected_bytes) is not int or expected_bytes < 0:
            raise ValueError(f"Invalid byte count in bundle manifest for {rel}")
        _ensure_no_symlink_components(files_root, rel, label="bundle files")
        candidate = files_root / PurePosixPath(rel)
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError(f"Bundle file missing or symlink: {rel}")
        actual_sha, actual_bytes = _sha256_file(candidate)
        if actual_sha != expected_sha or actual_bytes != expected_bytes:
            raise ValueError(
                f"Checksum mismatch for bundle file {rel}: expected {expected_sha}, got {actual_sha}."
            )

    # Ensure no unlisted files, directories, or symlinks exist inside bundle files/
    listed = set(files_map)
    expected_dirs = {
        parent.as_posix()
        for rel in listed
        for parent in PurePosixPath(rel).parents
        if parent.as_posix() != "."
    }
    for dirpath, dirnames, filenames in os.walk(files_root, topdown=True, followlinks=False, onerror=_raise_walk_error):
        current = Path(dirpath)
        for dname in dirnames:
            dpath = current / dname
            drel = dpath.relative_to(files_root).as_posix()
            if dpath.is_symlink():
                raise ValueError(f"Symlink forbidden inside bundle files: {drel}")
            if drel not in expected_dirs:
                raise ValueError(f"Unlisted directory inside bundle files/: {drel}")
        for fname in filenames:
            fpath = current / fname
            rel = fpath.relative_to(files_root).as_posix()
            if fpath.is_symlink():
                raise ValueError(f"Symlink forbidden inside bundle files: {rel}")
            if not fpath.is_file():
                raise ValueError(f"Non-regular file inside bundle files/: {rel}")
            if rel not in listed:
                raise ValueError(f"Unlisted file inside bundle files/: {rel}")

    recomputed_digest = _compute_bundle_digest(files_map)
    if recomputed_digest != expected_bundle_digest:
        raise ValueError(
            f"Bundle digest mismatch: manifest claims {expected_bundle_digest}, computed {recomputed_digest}."
        )
    return manifest


def verify_skills_bundle_report(bundle_dir, *, expected_digest=None, expected_revision=None):
    """Read-only verification report for a portable skills bundle directory."""
    clean_digest = _validate_sha256(expected_digest, label="expected bundle digest") if expected_digest is not None else None
    clean_revision = _validate_revision(expected_revision) if expected_revision is not None else None
    manifest = verify_skills_bundle(Path(bundle_dir))
    if clean_digest is not None and manifest["bundleDigest"] != clean_digest:
        raise ValueError(
            f"Bundle digest mismatch: expected {clean_digest}, got {manifest['bundleDigest']}."
        )
    if clean_revision is not None and manifest["revision"] != clean_revision:
        raise ValueError(
            f"Bundle revision mismatch: expected {clean_revision!r}, got {manifest['revision']!r}."
        )
    return {
        "mode": "bundle",
        "verified": True,
        "schemaVersion": manifest["schemaVersion"],
        "revision": manifest["revision"],
        "bundleDigest": manifest["bundleDigest"],
        "skillCount": len(manifest["skills"]),
        "fileCount": len(manifest["files"]),
        "skills": manifest["skills"],
        "files": manifest["files"],
    }


def _read_install_state(target_dir):
    state_file = target_dir / STATE_FILENAME
    if state_file.is_symlink():
        raise ValueError(f"Install state file cannot be a symlink: {state_file}")
    if not state_file.exists():
        return None
    if not state_file.is_file():
        raise ValueError(f"Expected regular install state file: {state_file}")
    data = _read_json_file_nofollow(
        state_file,
        max_bytes=MAX_STATE_BYTES,
        label="skills install state",
        invalid_json_message=f"Invalid JSON in install state: {state_file}",
    )
    if (
        not isinstance(data, dict)
        or data.get("schemaVersion") != STATE_SCHEMA_VERSION
        or set(data.keys()) != {"schemaVersion", "revision", "bundleDigest", "installedFiles"}
        or not isinstance(data.get("installedFiles"), dict)
    ):
        raise ValueError(f"Unsupported install state format: {state_file}")
    _validate_revision(data.get("revision"))
    bundle_digest = data.get("bundleDigest")
    if not isinstance(bundle_digest, str) or not SHA256_RE.fullmatch(bundle_digest):
        raise ValueError(f"Unsupported install state format: {state_file}")
    seen_rel_ci = set()
    for rel, sha in data["installedFiles"].items():
        try:
            _validate_rel_posix_path(rel)
        except ValueError:
            raise ValueError(f"Unsupported install state format: {state_file}") from None
        if rel.lower() in seen_rel_ci:
            raise ValueError(f"Unsupported install state format: {state_file}")
        seen_rel_ci.add(rel.lower())
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError(f"Unsupported install state format: {state_file}")
    return data


def _plan_skills_install(manifest, target_dir):
    previous_state = _read_install_state(target_dir) if target_dir.exists() else None
    previous_hashes = previous_state["installedFiles"] if previous_state is not None else {}

    plan_install = []
    plan_update = []
    plan_unchanged = []
    plan_preserved = []

    for rel, meta in sorted(manifest["files"].items()):
        _ensure_no_symlink_components(target_dir, rel, label="install target")
        dest = target_dir / PurePosixPath(rel)
        expected_sha = meta["sha256"]
        if not dest.exists():
            plan_install.append(rel)
            continue
        if not dest.is_file():
            raise ValueError(f"Install destination path is not a regular file: {dest}")
        current_sha, _ = _sha256_file(dest)
        if current_sha == expected_sha:
            plan_unchanged.append(rel)
        elif previous_hashes.get(rel) == current_sha:
            plan_update.append(rel)
        else:
            reason = "user-modified" if rel in previous_hashes else "pre-existing-unmanaged"
            plan_preserved.append({"path": rel, "reason": reason, "currentSha256": current_sha})

    state_already_current = (
        previous_state is not None
        and previous_state.get("bundleDigest") == manifest["bundleDigest"]
        and previous_state.get("revision") == manifest["revision"]
        and not plan_install
        and not plan_update
    )
    return previous_hashes, plan_install, plan_update, plan_unchanged, plan_preserved, state_already_current


def install_skills_bundle(bundle_dir, target_dir, dry_run=False):
    """Install or update a verified skills bundle locally, preserving user-modified files."""
    bundle_dir = Path(bundle_dir)
    target_dir = Path(target_dir)
    manifest = verify_skills_bundle(bundle_dir)
    _check_path_ancestors(target_dir, label="Install target directory")
    for directory in (*reversed(target_dir.absolute().parents), target_dir):
        if directory.is_symlink():
            raise ValueError(f"Install target directory or parent cannot be a symlink: {directory}")
        if directory.exists() and not directory.is_dir():
            raise ValueError(f"Install destination path is not a directory: {directory}")
    if _paths_overlap(bundle_dir, target_dir):
        raise ValueError("Install target directory must not overlap the source bundle directory.")

    (
        previous_hashes,
        plan_install,
        plan_update,
        plan_unchanged,
        plan_preserved,
        state_already_current,
    ) = _plan_skills_install(manifest, target_dir)

    if dry_run or (not plan_install and not plan_update and state_already_current):
        return {
            "bundleDigest": manifest["bundleDigest"],
            "revision": manifest["revision"],
            "targetDir": str(target_dir),
            "dryRun": dry_run,
            "updated": False,
            "installed": plan_install,
            "updatedFiles": plan_update,
            "unchanged": plan_unchanged,
            "preserved": plan_preserved,
            "writtenFiles": [],
        }

    target_dir.mkdir(parents=True, exist_ok=True)
    with _directory_lock(target_dir):
        (
            previous_hashes,
            plan_install,
            plan_update,
            plan_unchanged,
            plan_preserved,
            state_already_current,
        ) = _plan_skills_install(manifest, target_dir)
        if not plan_install and not plan_update and state_already_current:
            return {
                "bundleDigest": manifest["bundleDigest"],
                "revision": manifest["revision"],
                "targetDir": str(target_dir),
                "dryRun": False,
                "updated": False,
                "installed": [],
                "updatedFiles": [],
                "unchanged": plan_unchanged,
                "preserved": plan_preserved,
                "writtenFiles": [],
            }

        files_root = bundle_dir / "files"
        written = []
        rollback_actions = []  # list of (dest_path, prior_bytes_or_None)
        new_installed_hashes = dict(previous_hashes)
        try:
            for rel in plan_install + plan_update:
                _ensure_no_symlink_components(target_dir, rel, label="install target")
                src = files_root / PurePosixPath(rel)
                dest = target_dir / PurePosixPath(rel)
                prior_bytes = _read_regular_file_bytes(dest, label="installed skill file") if dest.exists() else None
                src_bytes = _read_regular_file_bytes(src, label="bundled skill file")
                expected = manifest["files"][rel]
                if len(src_bytes) != expected["bytes"] or hashlib.sha256(src_bytes).hexdigest() != expected["sha256"]:
                    raise ValueError(f"Bundled file changed during install for {rel}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                _write_atomic_bytes(dest, src_bytes)
                rollback_actions.append((dest, prior_bytes))
                actual_sha, actual_bytes = _sha256_file(dest)
                if actual_sha != expected["sha256"] or actual_bytes != expected["bytes"]:
                    raise ValueError(f"Install readback verification failed for {rel}")
                new_installed_hashes[rel] = actual_sha
                written.append(rel)

            for rel in plan_unchanged:
                new_installed_hashes[rel] = manifest["files"][rel]["sha256"]

            state_payload = (
                json.dumps(
                    {
                        "schemaVersion": STATE_SCHEMA_VERSION,
                        "revision": manifest["revision"],
                        "bundleDigest": manifest["bundleDigest"],
                        "installedFiles": dict(sorted(new_installed_hashes.items())),
                    },
                    indent=2,
                )
                + "\n"
            ).encode("utf-8")
            state_file = target_dir / STATE_FILENAME
            _write_atomic_bytes(state_file, state_payload)
        except Exception:
            for dest, prior_bytes in reversed(rollback_actions):
                try:
                    if prior_bytes is None:
                        if not dest.is_symlink() and dest.exists():
                            dest.unlink()
                    else:
                        _write_atomic_bytes(dest, prior_bytes)
                except Exception:
                    pass
            raise

    return {
        "bundleDigest": manifest["bundleDigest"],
        "revision": manifest["revision"],
        "targetDir": str(target_dir),
        "dryRun": False,
        "updated": bool(written) or not state_already_current,
        "installed": plan_install,
        "updatedFiles": plan_update,
        "unchanged": plan_unchanged,
        "preserved": plan_preserved,
        "writtenFiles": written,
    }


def verify_installed_skills(
    target_dir,
    *,
    bundle_dir=None,
    expected_digest=None,
    expected_revision=None,
    allow_modified=False,
):
    """Read-only integrity and drift audit for a local skills installation target."""
    target_dir = Path(target_dir)
    clean_digest = _validate_sha256(expected_digest, label="expected bundle digest") if expected_digest is not None else None
    clean_revision = _validate_revision(expected_revision) if expected_revision is not None else None

    _check_path_ancestors(target_dir, label="Install target directory")
    if target_dir.is_symlink() or not target_dir.is_dir():
        raise ValueError("Select a real installed skills directory.")

    bundle_manifest = None
    if bundle_dir is not None:
        bundle_dir = Path(bundle_dir)
        if _paths_overlap(bundle_dir, target_dir):
            raise ValueError("Install target directory must not overlap the source bundle directory.")
        bundle_manifest = verify_skills_bundle(bundle_dir)

    state = _read_install_state(target_dir)
    if state is None:
        raise ValueError(f"Missing skills install state file ({STATE_FILENAME}) in target directory.")

    if clean_digest is not None and state["bundleDigest"] != clean_digest:
        raise ValueError(
            f"Installed skills bundleDigest mismatch: expected {clean_digest}, got {state['bundleDigest']}."
        )
    if clean_revision is not None and state["revision"] != clean_revision:
        raise ValueError(
            f"Installed skills revision mismatch: expected {clean_revision!r}, got {state['revision']!r}."
        )

    installed_files = state["installedFiles"]
    clean = []
    modified = []
    missing = []

    for rel, recorded_sha in sorted(installed_files.items()):
        _ensure_no_symlink_components(target_dir, rel, label="install target")
        dest = target_dir / PurePosixPath(rel)
        if not dest.exists():
            missing.append(rel)
            continue
        if not dest.is_file():
            raise ValueError(f"Installed skill path is not a regular file: {rel}")
        actual_sha, _ = _sha256_file(dest)
        if actual_sha == recorded_sha:
            clean.append(rel)
        else:
            modified.append(
                {
                    "path": rel,
                    "recordedSha256": recorded_sha,
                    "actualSha256": actual_sha,
                }
            )

    managed_skill_names = {PurePosixPath(rel).parts[0] for rel in installed_files}
    if bundle_manifest is not None:
        managed_skill_names.update(skill["name"] for skill in bundle_manifest["skills"])

    unmanaged_files = []
    for skill_name in sorted(managed_skill_names):
        skill_root = target_dir / skill_name
        if skill_root.is_symlink():
            raise ValueError(f"Refusing to traverse symlink in install target: {skill_name}")
        if not skill_root.exists():
            continue
        if not skill_root.is_dir():
            raise ValueError(f"Managed skill entry in install target is not a directory: {skill_name}")
        for dirpath, dirnames, filenames in os.walk(
            skill_root, topdown=True, followlinks=False, onerror=_raise_walk_error
        ):
            current = Path(dirpath)
            dirnames.sort()
            filenames.sort()
            for dname in dirnames:
                dpath = current / dname
                rel = f"{skill_name}/{dpath.relative_to(skill_root).as_posix()}"
                if dpath.is_symlink():
                    raise ValueError(f"Symlink forbidden inside installed skill directory: {rel}")
            for fname in filenames:
                fpath = current / fname
                rel = f"{skill_name}/{fpath.relative_to(skill_root).as_posix()}"
                if fpath.is_symlink() or not fpath.is_file():
                    raise ValueError(f"Non-regular file or symlink inside installed skill directory: {rel}")
                if rel not in installed_files:
                    unmanaged_files.append(rel)

    unmanaged_files.sort()

    bundle_comparison = None
    bundle_ok = True
    if bundle_manifest is not None:
        bundle_files = bundle_manifest["files"]
        digest_matches = state["bundleDigest"] == bundle_manifest["bundleDigest"]
        revision_matches = state["revision"] == bundle_manifest["revision"]
        missing_from_state = sorted(set(bundle_files) - set(installed_files))
        removed_from_bundle = sorted(set(installed_files) - set(bundle_files))
        outdated_from_bundle = sorted(
            rel
            for rel in sorted(set(bundle_files) & set(installed_files))
            if installed_files[rel] != bundle_files[rel]["sha256"]
        )
        bundle_comparison = {
            "bundleDigest": bundle_manifest["bundleDigest"],
            "revision": bundle_manifest["revision"],
            "digestMatches": digest_matches,
            "revisionMatches": revision_matches,
            "missingFromState": missing_from_state,
            "removedFromBundle": removed_from_bundle,
            "outdatedFromBundle": outdated_from_bundle,
        }
        modified_paths = {item["path"] for item in modified}
        unexplained_outdated = [rel for rel in outdated_from_bundle if rel not in modified_paths]
        bundle_ok = (
            digest_matches
            and revision_matches
            and not missing_from_state
            and not removed_from_bundle
            and (not outdated_from_bundle if not allow_modified else not unexplained_outdated)
        )

    verified = (
        not missing
        and not unmanaged_files
        and (not modified or allow_modified)
        and bundle_ok
    )

    result = {
        "mode": "installed",
        "verified": verified,
        "schemaVersion": state["schemaVersion"],
        "revision": state["revision"],
        "bundleDigest": state["bundleDigest"],
        "allowModified": bool(allow_modified),
        "managedFileCount": len(installed_files),
        "clean": clean,
        "modified": modified,
        "missing": missing,
        "unmanagedFiles": unmanaged_files,
    }
    if bundle_comparison is not None:
        result["bundleComparison"] = bundle_comparison
    return result


def _safe_markdown_fence(text):
    longest = 0
    for match in re.finditer(r"`+", text):
        longest = max(longest, len(match.group(0)))
    return "`" * max(3, longest + 1)


def render_skills_mirror(bundle_dir):
    """Generate a deterministic single-file Markdown mirror of a verified skills bundle."""
    bundle_dir = Path(bundle_dir)
    manifest = verify_skills_bundle(bundle_dir)
    files_root = bundle_dir / "files"
    lines = [
        "# Portable AIWA Skills Mirror",
        "",
        f"- **Revision:** `{manifest['revision']}`",
        f"- **Bundle digest:** `{manifest['bundleDigest']}`",
        f"- **Skills:** {len(manifest['skills'])}",
        f"- **Files:** {len(manifest['files'])}",
        "",
        "## Bundle manifest",
        "",
        "| Skill | File | Bytes | SHA-256 |",
        "| --- | --- | ---: | --- |",
    ]
    for skill in manifest["skills"]:
        for rel in skill["files"]:
            meta = manifest["files"][rel]
            lines.append(f"| `{skill['name']}` | `{rel}` | {meta['bytes']} | `{meta['sha256']}` |")

    for skill in manifest["skills"]:
        lines.extend(["", f"## Skill: `{skill['name']}`"])
        ordered_files = [skill["entry"]] + [f for f in skill["files"] if f != skill["entry"]]
        for rel in ordered_files:
            meta = manifest["files"][rel]
            raw_bytes = _read_regular_file_bytes(files_root / PurePosixPath(rel), label="bundled skill file")
            if len(raw_bytes) != meta["bytes"] or hashlib.sha256(raw_bytes).hexdigest() != meta["sha256"]:
                raise ValueError(f"Checksum mismatch while rendering mirror for {rel}")
            lines.extend(["", f"### File: `{rel}` (`sha256:{meta['sha256']}`)", ""])
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                lines.append(f"Binary resource ({meta['bytes']} bytes, SHA-256 `{meta['sha256']}`).")
                continue
            fence = _safe_markdown_fence(text)
            lang = "markdown" if rel.lower().endswith(".md") else ""
            lines.append(f"{fence}{lang}")
            lines.append(text.rstrip("\n"))
            lines.append(fence)

    markdown = "\n".join(lines) + "\n"
    mirror_digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    return {
        "revision": manifest["revision"],
        "bundleDigest": manifest["bundleDigest"],
        "mirrorDigest": mirror_digest,
        "skillCount": len(manifest["skills"]),
        "fileCount": len(manifest["files"]),
    }, markdown
