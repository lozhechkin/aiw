"""Portable skills bundle builder, verified local installer, and single-file Markdown mirror (DEV-15..DEV-17)."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import unicodedata

BUNDLE_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
STATE_FILENAME = ".aiwa-skills-state.json"
SKILL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", re.ASCII)
SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
FORBIDDEN_NAMES = frozenset({".git", ".hg", ".svn", ".env"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx")


def _raise_walk_error(error):
    raise ValueError(f"Cannot traverse skill directory: {error}") from None


def _sha256_file(path):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _compute_bundle_digest(files_map):
    overall = hashlib.sha256()
    for rel in sorted(files_map):
        meta = files_map[rel]
        overall.update(f"{rel}\0{meta['bytes']}\0{meta['sha256']}\n".encode("utf-8"))
    return overall.hexdigest()


def _validate_revision(revision):
    if not isinstance(revision, str) or not revision.strip():
        raise ValueError("Supply a non-empty --revision label.")
    if any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in revision):
        raise ValueError("Use single-line plain text without control characters for --revision.")
    return revision.strip()


def _validate_rel_posix_path(rel):
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        raise ValueError(f"Invalid relative bundle path: {rel!r}")
    parts = PurePosixPath(rel).parts
    if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Invalid relative bundle path: {rel!r}")
    if not SKILL_NAME_RE.fullmatch(parts[0]):
        raise ValueError(f"Invalid skill directory name in manifest: {parts[0]!r}")
    return parts


def _check_forbidden(name, rel):
    lowered = name.lower()
    if lowered in FORBIDDEN_NAMES or lowered.startswith(".env."):
        raise ValueError(f"Refusing to bundle sensitive or VCS path: {rel}")
    if any(lowered.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        raise ValueError(f"Refusing to bundle key or credential file: {rel}")


def _paths_overlap(a, b):
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def build_skills_bundle(skill_dirs, output_dir, revision="unversioned"):
    """Build a deterministic portable skills bundle from selected SKILL.md directories."""
    if not skill_dirs:
        raise ValueError("Pass at least one --skill-dir containing SKILL.md.")
    clean_revision = _validate_revision(revision)
    if output_dir.is_symlink():
        raise ValueError(f"Bundle output directory cannot be a symlink: {output_dir}")
    if output_dir.parent.is_symlink() or not output_dir.parent.is_dir():
        raise ValueError(f"Bundle output parent must be a real directory: {output_dir.parent}")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"Bundle output exists and is not a directory: {output_dir}")

    collected = {}  # rel_posix -> (src_path, sha256, size)
    skill_records = []
    seen_skills = set()

    for raw_dir in sorted((Path(d) for d in skill_dirs), key=lambda p: (p.name, str(p))):
        if raw_dir.is_symlink() or not raw_dir.is_dir():
            raise ValueError(f"Expected a real skill directory: {raw_dir}")
        if _paths_overlap(raw_dir, output_dir):
            raise ValueError(f"Bundle output directory must not overlap skill directory: {raw_dir}")
        skill_name = raw_dir.name
        if not SKILL_NAME_RE.fullmatch(skill_name):
            raise ValueError(f"Invalid skill directory name: {skill_name}")
        if skill_name in seen_skills:
            raise ValueError(f"Duplicate skill directory name: {skill_name}")
        seen_skills.add(skill_name)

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
                _check_forbidden(fname, rel)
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

    # Stage into a sibling directory and swap cleanly
    stage_dir = Path(tempfile.mkdtemp(prefix=".aiwa-bundle-stage-", dir=output_dir.parent))
    backup_parent = None
    try:
        files_root = stage_dir / "files"
        files_root.mkdir()
        for rel, (src_path, expected_sha, expected_size) in sorted(collected.items()):
            dest = files_root / PurePosixPath(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_path, dest)
            actual_sha, actual_size = _sha256_file(dest)
            if actual_sha != expected_sha or actual_size != expected_size:
                raise ValueError(f"Staged bundle readback mismatch for {rel}")
        (stage_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")
        verify_skills_bundle(stage_dir)

        if output_dir.exists():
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


def verify_skills_bundle(bundle_dir):
    """Verify manifest schema, every file's SHA-256 and size, and overall bundleDigest."""
    if bundle_dir.is_symlink() or not bundle_dir.is_dir():
        raise ValueError(f"Expected a real bundle directory: {bundle_dir}")
    manifest_file = bundle_dir / "manifest.json"
    files_root = bundle_dir / "files"
    if manifest_file.is_symlink() or not manifest_file.is_file():
        raise ValueError(f"Missing bundle manifest.json: {manifest_file}")
    if files_root.is_symlink() or not files_root.is_dir():
        raise ValueError(f"Missing bundle files directory: {files_root}")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"Invalid JSON in bundle manifest: {manifest_file}") from None

    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != BUNDLE_SCHEMA_VERSION:
        raise ValueError("Unsupported skills bundle manifest schemaVersion.")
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
    skills_files_union = set()
    for skill in skills_list:
        if not isinstance(skill, dict):
            raise ValueError("Invalid skill entry in skills bundle manifest.")
        sname = skill.get("name")
        if not isinstance(sname, str) or not SKILL_NAME_RE.fullmatch(sname):
            raise ValueError(f"Invalid skill name in skills bundle manifest: {sname!r}")
        if sname in seen_skills:
            raise ValueError(f"Duplicate skill entry in skills bundle manifest: {sname}")
        seen_skills.add(sname)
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

    for rel, meta in sorted(files_map.items()):
        _validate_rel_posix_path(rel)
        if not isinstance(meta, dict):
            raise ValueError(f"Invalid file metadata in bundle manifest for {rel}")
        expected_sha = meta.get("sha256")
        expected_bytes = meta.get("bytes")
        if not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha):
            raise ValueError(f"Invalid SHA-256 in bundle manifest for {rel}")
        if type(expected_bytes) is not int or expected_bytes < 0:
            raise ValueError(f"Invalid byte count in bundle manifest for {rel}")
        candidate = files_root / PurePosixPath(rel)
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError(f"Bundle file missing or symlink: {rel}")
        actual_sha, actual_bytes = _sha256_file(candidate)
        if actual_sha != expected_sha or actual_bytes != expected_bytes:
            raise ValueError(
                f"Checksum mismatch for bundle file {rel}: expected {expected_sha}, got {actual_sha}."
            )

    # Ensure no unlisted files exist inside bundle files/
    listed = set(files_map)
    for dirpath, dirnames, filenames in os.walk(files_root, topdown=True, followlinks=False, onerror=_raise_walk_error):
        current = Path(dirpath)
        for dname in dirnames:
            if (current / dname).is_symlink():
                raise ValueError(f"Symlink forbidden inside bundle files: {dname}")
        for fname in filenames:
            fpath = current / fname
            rel = fpath.relative_to(files_root).as_posix()
            if fpath.is_symlink():
                raise ValueError(f"Symlink forbidden inside bundle files: {rel}")
            if rel not in listed:
                raise ValueError(f"Unlisted file inside bundle files/: {rel}")

    recomputed_digest = _compute_bundle_digest(files_map)
    if recomputed_digest != expected_bundle_digest:
        raise ValueError(
            f"Bundle digest mismatch: manifest claims {expected_bundle_digest}, computed {recomputed_digest}."
        )
    return manifest


def _read_install_state(target_dir):
    state_file = target_dir / STATE_FILENAME
    if state_file.is_symlink():
        raise ValueError(f"Install state file cannot be a symlink: {state_file}")
    if not state_file.exists():
        return None
    if not state_file.is_file():
        raise ValueError(f"Expected regular install state file: {state_file}")
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"Invalid JSON in install state: {state_file}") from None
    if (
        not isinstance(data, dict)
        or data.get("schemaVersion") != STATE_SCHEMA_VERSION
        or not isinstance(data.get("installedFiles"), dict)
    ):
        raise ValueError(f"Unsupported install state format: {state_file}")
    _validate_revision(data.get("revision"))
    bundle_digest = data.get("bundleDigest")
    if not isinstance(bundle_digest, str) or not SHA256_RE.fullmatch(bundle_digest):
        raise ValueError(f"Unsupported install state format: {state_file}")
    for rel, sha in data["installedFiles"].items():
        _validate_rel_posix_path(rel)
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError(f"Unsupported install state format: {state_file}")
    return data


def _ensure_no_symlink_components(base_dir, rel_posix):
    current = base_dir
    parts = PurePosixPath(rel_posix).parts
    for idx, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing to write through a symlink in install target: {current}")
        if idx < len(parts) - 1 and current.exists() and not current.is_dir():
            raise ValueError(f"Install destination parent is not a directory: {current}")


def install_skills_bundle(bundle_dir, target_dir, dry_run=False):
    """Install or update a verified skills bundle locally, preserving user-modified files."""
    manifest = verify_skills_bundle(bundle_dir)
    if target_dir.is_symlink() or target_dir.parent.is_symlink():
        raise ValueError(f"Install target directory or parent cannot be a symlink: {target_dir}")
    if target_dir.exists():
        if not target_dir.is_dir():
            raise ValueError(f"Install target exists and is not a directory: {target_dir}")
    else:
        ancestor = target_dir.parent
        while not ancestor.exists() and not ancestor.is_symlink() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if ancestor.is_symlink() or not ancestor.is_dir():
            raise ValueError(f"Install target parent must be a real directory: {ancestor}")
    if _paths_overlap(bundle_dir, target_dir):
        raise ValueError("Install target directory must not overlap the source bundle directory.")

    previous_state = _read_install_state(target_dir) if target_dir.exists() else None
    previous_hashes = previous_state["installedFiles"] if previous_state is not None else {}

    plan_install = []
    plan_update = []
    plan_unchanged = []
    plan_preserved = []

    for rel, meta in sorted(manifest["files"].items()):
        _ensure_no_symlink_components(target_dir, rel)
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
    files_root = bundle_dir / "files"
    written = []
    new_installed_hashes = dict(previous_hashes)
    for rel in plan_install + plan_update:
        src = files_root / PurePosixPath(rel)
        dest = target_dir / PurePosixPath(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        actual_sha, actual_bytes = _sha256_file(dest)
        expected = manifest["files"][rel]
        if actual_sha != expected["sha256"] or actual_bytes != expected["bytes"]:
            raise ValueError(f"Install readback verification failed for {rel}")
        new_installed_hashes[rel] = actual_sha
        written.append(rel)

    for rel in plan_unchanged:
        new_installed_hashes[rel] = manifest["files"][rel]["sha256"]

    state_payload = json.dumps({
        "schemaVersion": STATE_SCHEMA_VERSION,
        "revision": manifest["revision"],
        "bundleDigest": manifest["bundleDigest"],
        "installedFiles": dict(sorted(new_installed_hashes.items())),
    }, indent=2) + "\n"
    state_file = target_dir / STATE_FILENAME
    state_file.write_text(state_payload, encoding="utf-8")
    if state_file.read_text(encoding="utf-8") != state_payload:
        raise ValueError(f"Install state readback verification failed: {state_file}")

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


def _safe_markdown_fence(text):
    longest = 0
    for match in re.finditer(r"`+", text):
        longest = max(longest, len(match.group(0)))
    return "`" * max(3, longest + 1)


def render_skills_mirror(bundle_dir):
    """Generate a deterministic single-file Markdown mirror of a verified skills bundle."""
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
            raw_bytes = (files_root / PurePosixPath(rel)).read_bytes()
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
