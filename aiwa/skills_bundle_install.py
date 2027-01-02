"""Local skills bundle installation, drift verification, and Markdown mirror rendering."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

from . import skills_bundle as _sb
from .skills_bundle import (
    MAX_STATE_BYTES,
    SHA256_RE,
    STATE_FILENAME,
    STATE_SCHEMA_VERSION,
    _check_path_ancestors,
    _directory_lock,
    _ensure_no_symlink_components,
    _paths_overlap,
    _raise_walk_error,
    _read_json_file_nofollow,
    _read_regular_file_bytes,
    _sha256_file,
    _validate_rel_posix_path,
    _validate_revision,
    _validate_sha256,
    _write_atomic_bytes,
    verify_skills_bundle,
)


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
                _sb._write_atomic_bytes(dest, src_bytes)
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
            _sb._write_atomic_bytes(state_file, state_payload)
        except Exception:
            for dest, prior_bytes in reversed(rollback_actions):
                try:
                    if prior_bytes is None:
                        if not dest.is_symlink() and dest.exists():
                            dest.unlink()
                    else:
                        _sb._write_atomic_bytes(dest, prior_bytes)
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
