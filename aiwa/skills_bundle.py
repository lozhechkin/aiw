"""Portable skills bundle builder, verifier, local installer, and single-file Markdown mirror (DEV-15..DEV-17)."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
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
        from .aiworkspace import checkout_registry_lock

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


sys.modules.setdefault("skills_bundle", sys.modules[__name__])

from .skills_bundle_install import (  # noqa: E402
    _read_install_state,
    _plan_skills_install,
    install_skills_bundle,
    verify_installed_skills,
    _safe_markdown_fence,
    render_skills_mirror,
)
