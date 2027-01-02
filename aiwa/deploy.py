"""Opt-in static-site preview verification and gated production promotion."""

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEPLOY_SCHEMA_VERSION = 1
SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
COMMIT_SHA_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
FORBIDDEN_NAMES = frozenset({".git", ".hg", ".svn", ".env"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_https_url(value, label="URL"):
    if (
        not isinstance(value, str)
        or not value
        or any(c.isspace() or unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in value)
    ):
        raise ValueError(f"Use an HTTPS {label} without whitespace or control characters.")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"Use an HTTPS {label} without embedded credentials, query, or fragment.")
    return value


def validate_digest(value):
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError("Use a 64-character lowercase hexadecimal SHA-256 build digest.")
    return value


def validate_commit_sha(value):
    if not isinstance(value, str) or not COMMIT_SHA_RE.fullmatch(value):
        raise ValueError("Use a 40-character lowercase hexadecimal Git commit SHA.")
    return value


def paths_overlap(first, second):
    a = first.resolve()
    b = second.resolve()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def check_path_ancestors(path, message="Selected path must not pass through a symlink."):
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


def ensure_outside_workspace(root, path, label):
    if paths_overlap(root, path):
        raise ValueError(f"Keep static site {label} outside the synced workspace: {path}")


def validate_recorded_target_dir(root, raw_target_dir, label="deploy target directory"):
    if (
        not isinstance(raw_target_dir, str)
        or not raw_target_dir.strip()
        or any(unicodedata.category(ch) in {"Cc", "Zl", "Zp", "Cs"} for ch in raw_target_dir)
    ):
        raise ValueError(f"Invalid {label}.")
    target_path = Path(raw_target_dir)
    if not target_path.is_absolute():
        raise ValueError(f"Recorded {label} must be an absolute path: {raw_target_dir}")
    check_path_ancestors(target_path, f"Recorded {label} must not pass through a symlink: {raw_target_dir}")
    if root is not None:
        ensure_outside_workspace(Path(root), target_path, label)
    return target_path


def _check_forbidden_component(name, rel_path):
    lowered = name.lower()
    if lowered in FORBIDDEN_NAMES or lowered.startswith(".env."):
        raise ValueError(f"Refusing to publish sensitive or VCS path: {rel_path}")
    if any(lowered.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        raise ValueError(f"Refusing to publish key or credential file: {rel_path}")


def _raise_walk_error(error):
    raise error


def build_manifest(source_dir):
    if source_dir.is_symlink() or not source_dir.is_dir():
        raise ValueError(f"Expected a real static site directory: {source_dir}")
    index_file = source_dir / "index.html"
    if index_file.is_symlink() or not index_file.is_file():
        raise ValueError(f"Static site directory must contain a regular index.html: {source_dir}")

    files = {}
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(source_dir, topdown=True, followlinks=False, onerror=_raise_walk_error):
        current = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for dname in dirnames:
            dpath = current / dname
            rel = dpath.relative_to(source_dir).as_posix()
            if dpath.is_symlink():
                raise ValueError(f"Refusing to publish symlink inside static site: {rel}")
            _check_forbidden_component(dname, rel)
        for fname in filenames:
            fpath = current / fname
            rel = fpath.relative_to(source_dir).as_posix()
            if fpath.is_symlink() or not fpath.is_file():
                raise ValueError(f"Refusing to publish non-regular file or symlink: {rel}")
            _check_forbidden_component(fname, rel)
            digest = hashlib.sha256()
            size = 0
            with fpath.open("rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
                    size += len(chunk)
            files[rel] = {"sha256": digest.hexdigest(), "bytes": size}
            total_bytes += size

    overall = hashlib.sha256()
    for rel in sorted(files):
        meta = files[rel]
        overall.update(f"{rel}\0{meta['bytes']}\0{meta['sha256']}\n".encode("utf-8"))

    return {
        "buildDigest": overall.hexdigest(),
        "fileCount": len(files),
        "totalBytes": total_bytes,
        "files": files,
    }


def verify_published_url(base_url, manifest):
    """Read back every file in manifest over HTTPS and verify byte-for-byte SHA-256."""
    validate_https_url(base_url, label="published URL")
    base = base_url.rstrip("/") + "/"
    opener = build_opener(NoRedirect())
    for rel in sorted(manifest["files"]):
        expected = manifest["files"][rel]
        target_url = base + quote(rel, safe="/")
        request = Request(target_url, method="GET")
        try:
            with opener.open(request, timeout=25) as response:
                status = response.status if hasattr(response, "status") else response.getcode()
                if status != 200:
                    raise ValueError(
                        f"Published URL verification failed for {rel}: HTTP {status}."
                    )
                digest = hashlib.sha256()
                received = 0
                max_bytes = expected["bytes"] + 1
                while True:
                    chunk = response.read(min(65536, max_bytes - received))
                    if not chunk:
                        break
                    digest.update(chunk)
                    received += len(chunk)
                    if received > expected["bytes"]:
                        raise ValueError(
                            f"Published URL size mismatch for {rel}: exceeded expected {expected['bytes']} bytes."
                        )
        except HTTPError as error:
            code = error.code
            error.close()
            raise ValueError(
                f"Published URL verification failed for {rel}: HTTP {code}."
            ) from None
        except (URLError, OSError):
            raise ValueError(
                f"Published URL verification could not fetch {rel} from {base_url}."
            ) from None
        if received != expected["bytes"] or digest.hexdigest() != expected["sha256"]:
            raise ValueError(
                f"Published URL content mismatch for {rel}: remote bytes differ from build digest."
            )
    return True


def _copy_tree_regular(source_dir, dest_dir):
    for dirpath, dirnames, filenames in os.walk(source_dir, topdown=True, followlinks=False, onerror=_raise_walk_error):
        current = Path(dirpath)
        rel_dir = current.relative_to(source_dir)
        out_dir = dest_dir / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        dirnames.sort()
        filenames.sort()
        for fname in filenames:
            src_file = current / fname
            dst_file = out_dir / fname
            if src_file.is_symlink() or not src_file.is_file():
                raise ValueError(f"Refusing to copy non-regular file: {src_file}")
            shutil.copyfile(src_file, dst_file)


def _apply_posix_serving_modes(stage_dir, previous_dir):
    if os.name != "posix":
        return None
    root_mode = 0o700
    if previous_dir is not None:
        root_mode = stat.S_IMODE(previous_dir.stat().st_mode) & 0o775
    for dirpath, _, filenames in os.walk(stage_dir, onerror=_raise_walk_error):
        current = Path(dirpath)
        rel = current.relative_to(stage_dir)
        previous = previous_dir / rel if previous_dir is not None else None
        mode = root_mode if current == stage_dir else stat.S_IMODE(current.parent.stat().st_mode)
        if previous is not None and previous.is_dir():
            mode = stat.S_IMODE(previous.stat().st_mode) & 0o775
        os.chmod(current, mode)
        for name in filenames:
            old_file = previous / name if previous is not None else None
            file_mode = mode & 0o664
            if old_file is not None and old_file.is_file():
                file_mode = stat.S_IMODE(old_file.stat().st_mode) & 0o664
            os.chmod(current / name, file_mode)
    return root_mode


def _revalidate_captured_previous(backup_dir, has_existing_files, managed_digest):
    if has_existing_files:
        try:
            captured = build_manifest(backup_dir)
        except (OSError, ValueError):
            return False
        return captured["buildDigest"] == managed_digest
    try:
        return not any(backup_dir.iterdir())
    except OSError:
        return False


def _remove_retired_backup(backup_parent):
    try:
        shutil.rmtree(backup_parent)
    except PermissionError:
        if os.name != "posix":
            raise
        # The verified switch is complete. Only relax directory permissions
        # inside the disposable backup, never on the active or recovery site.
        for directory, _, _ in os.walk(backup_parent, followlinks=False, onerror=_raise_walk_error):
            metadata = os.lstat(directory)
            if stat.S_ISDIR(metadata.st_mode) and metadata.st_uid == os.geteuid():
                os.chmod(directory, stat.S_IMODE(metadata.st_mode) | stat.S_IRWXU)
        shutil.rmtree(backup_parent)


def mirror_static_site(source_dir, target_dir, expected_digest, managed_digest=None):
    """Safely mirror source_dir into target_dir with concurrent-edit, permission, and rollback guards.

    A non-empty target_dir is only replaced when it already matches expected_digest
    (idempotent no-op) or matches managed_digest previously recorded in DEPLOY.json.
    """
    validate_digest(expected_digest)
    if managed_digest is not None:
        validate_digest(managed_digest)
    if target_dir.is_symlink():
        raise ValueError(f"Deploy target cannot be a symlink: {target_dir}")
    if target_dir.parent.is_symlink() or not target_dir.parent.is_dir():
        raise ValueError(f"Deploy target parent must be a real directory: {target_dir.parent}")
    if paths_overlap(source_dir, target_dir):
        raise ValueError("Deploy target directory must not overlap the source build directory.")
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError(f"Deploy target exists and is not a directory: {target_dir}")

    has_existing_files = target_dir.exists() and any(target_dir.iterdir())
    if has_existing_files:
        try:
            existing_manifest = build_manifest(target_dir)
        except ValueError:
            existing_manifest = None
        if existing_manifest is not None and existing_manifest["buildDigest"] == expected_digest:
            return False
        if managed_digest is None:
            raise ValueError(
                f"Refusing to replace non-empty directory not managed by DEPLOY.json: {target_dir}. "
                "Use a new or empty target directory."
            )
        if existing_manifest is None or existing_manifest["buildDigest"] != managed_digest:
            raise ValueError(
                f"Refusing to replace target directory whose contents differ from DEPLOY.json: {target_dir}."
            )

    expected_target = target_dir.stat() if target_dir.exists() else None
    stage_dir = Path(tempfile.mkdtemp(prefix=".aiwa-deploy-stage-", dir=target_dir.parent))
    backup_parent = None
    backup_dir = None
    switched = False
    try:
        _copy_tree_regular(source_dir, stage_dir)
        staged_manifest = build_manifest(stage_dir)
        if staged_manifest["buildDigest"] != expected_digest:
            raise ValueError("Staged static site digest mismatch before switch.")

        if target_dir.exists() != (expected_target is not None):
            raise ValueError("Target directory changed during staging; leaving the current destination untouched.")
        if expected_target is not None:
            backup_parent = Path(tempfile.mkdtemp(prefix=".aiwa-deploy-backup-", dir=target_dir.parent))
            backup_dir = backup_parent / "previous"
            target_dir.rename(backup_dir)
            same_target = os.path.samestat(backup_dir.lstat(), expected_target)
            if not same_target or not _revalidate_captured_previous(backup_dir, has_existing_files, managed_digest):
                try:
                    backup_dir.rename(target_dir)
                except Exception as restore_error:
                    raise ValueError(
                        f"Target directory changed during staging and restore failed ({restore_error}); "
                        f"edited contents preserved at: {backup_dir}"
                    ) from None
                shutil.rmtree(backup_parent, ignore_errors=True)
                raise ValueError(
                    f"Target directory changed during staging; aborted switch and restored edited contents at: {target_dir}"
                )
        try:
            # Use the captured tree so permission changes made during staging survive.
            applied_posix_mode = _apply_posix_serving_modes(stage_dir, backup_dir)
            stage_dir.rename(target_dir)
            stage_dir = None
            switched = True
            verified = build_manifest(target_dir)
            if verified["buildDigest"] != expected_digest:
                raise ValueError("Post-switch static site readback digest mismatch.")
            if applied_posix_mode is not None:
                actual_mode = stat.S_IMODE(target_dir.stat().st_mode) & 0o777
                if actual_mode != applied_posix_mode:
                    raise ValueError(
                        f"Post-switch permission mismatch: expected {oct(applied_posix_mode)}, got {oct(actual_mode)}."
                    )
        except Exception as switch_error:
            if backup_dir is not None and backup_dir.exists():
                failed_dir = backup_parent / "failed"
                try:
                    if switched and target_dir.exists() and not target_dir.is_symlink():
                        target_dir.rename(failed_dir)
                    backup_dir.rename(target_dir)
                except Exception as rollback_error:
                    raise ValueError(
                        f"Deploy switch failed ({switch_error}) and rollback failed ({rollback_error}); "
                        f"recovery copy preserved at: {backup_dir}"
                    ) from None
                shutil.rmtree(backup_parent, ignore_errors=True)
            elif switched and target_dir.exists() and not target_dir.is_symlink():
                shutil.rmtree(target_dir, ignore_errors=True)
            raise

        if backup_parent is not None:
            try:
                _remove_retired_backup(backup_parent)
            except OSError as error:
                # The new target already passed readback. Report cleanup
                # separately so callers can still persist the actual result.
                print(f"Verified site active; retired backup cleanup incomplete at {backup_parent}: {error}",
                      file=sys.stderr)
        return True
    finally:
        if stage_dir is not None and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def _validate_stage_record(stage, name):
    if stage is None:
        return None
    if not isinstance(stage, dict):
        raise ValueError(f"Invalid {name} deploy record.")
    if stage.get("verified") is not True:
        raise ValueError(f"Deploy {name} record must be verified.")
    validate_digest(stage.get("buildDigest"))
    date_val = stage.get("date")
    if not isinstance(date_val, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_val, re.ASCII):
        raise ValueError(f"Invalid date in {name} deploy record.")
    try:
        datetime.date.fromisoformat(date_val)
    except ValueError:
        raise ValueError(f"Invalid date in {name} deploy record.") from None
    file_count = stage.get("fileCount")
    total_bytes = stage.get("totalBytes")
    if type(file_count) is not int or file_count < 1 or type(total_bytes) is not int or total_bytes < 0:
        raise ValueError(f"Invalid file metrics in {name} deploy record.")
    commit_sha = stage.get("commitSha")
    if commit_sha is not None:
        validate_commit_sha(commit_sha)
    target_dir = stage.get("targetDir")
    if target_dir is not None and (
        not isinstance(target_dir, str)
        or not target_dir.strip()
        or any(unicodedata.category(ch) in {"Cc", "Zl", "Zp", "Cs"} for ch in target_dir)
    ):
        raise ValueError(f"Invalid targetDir in {name} deploy record.")
    url = stage.get("url")
    if url is not None:
        validate_https_url(url, label=f"{name} URL")
    local_verified = stage.get("localVerified")
    url_verified = stage.get("urlVerified")
    if type(local_verified) is not bool or type(url_verified) is not bool:
        raise ValueError(f"Deploy {name} record must include boolean localVerified and urlVerified flags.")
    if local_verified and target_dir is None:
        raise ValueError(f"Deploy {name} record claims localVerified without targetDir.")
    if url_verified and url is None:
        raise ValueError(f"Deploy {name} record claims urlVerified without url.")
    if not (local_verified or url_verified):
        raise ValueError(
            f"Deploy {name} record cannot claim verified without local directory or HTTPS readback proof."
        )
    return stage


def validate_deploy_record(data, expected_slug):
    if not isinstance(data, dict) or data.get("schemaVersion") != DEPLOY_SCHEMA_VERSION:
        raise ValueError("Unsupported DEPLOY.json schema version.")
    if data.get("slug") != expected_slug:
        raise ValueError(f"DEPLOY.json slug mismatch: expected {expected_slug}.")
    preview = _validate_stage_record(data.get("preview"), "preview")
    production = _validate_stage_record(data.get("production"), "production")
    if production is not None:
        if preview is None:
            raise ValueError("DEPLOY.json cannot record production without a verified preview.")
        if production.get("previewDigest") != production["buildDigest"]:
            raise ValueError("DEPLOY.json production record must cite the matching verified preview digest.")
    record = {
        "schemaVersion": DEPLOY_SCHEMA_VERSION,
        "slug": expected_slug,
        "preview": preview,
        "production": production,
    }

    if "pendingHandoff" in data:
        pending = data["pendingHandoff"]
        if not isinstance(pending, dict) or pending.get("stage") not in ("preview", "production"):
            raise ValueError("Invalid pending deploy handoff.")
        validate_digest(pending.get("previousHandoffDigest"))
        record["pendingHandoff"] = pending
    return record


def _unique_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key in deploy record.")
        result[key] = value
    return result


def read_deploy_record(project_dir, expected_slug=None):
    record_file = project_dir / "DEPLOY.json"
    if record_file.is_symlink():
        raise ValueError(f"Expected a regular file: {record_file}")
    if not record_file.exists():
        return None
    if not record_file.is_file():
        raise ValueError(f"Expected a regular file: {record_file}")
    try:
        raw = json.loads(record_file.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_keys)
    except ValueError:
        raise ValueError(f"Invalid JSON in deploy record: {record_file}") from None
    return validate_deploy_record(
        raw, project_dir.name if expected_slug is None else expected_slug
    )


def format_deploy_record(record):
    return json.dumps(record, indent=2) + "\n"


def _build_stage_status(stage, stage_name, *, root=None, check_local=False, shareable=False):
    if stage is None:
        return None
    raw_target = stage.get("targetDir")
    has_target = raw_target is not None
    raw_url = stage.get("url")
    has_url = raw_url is not None
    local_status = "none"
    if has_target:
        if not check_local:
            local_status = "not_checked"
        else:
            try:
                validated_target = validate_recorded_target_dir(
                    root, raw_target, f"{stage_name} target directory"
                )
                manifest = build_manifest(validated_target)
                local_status = (
                    "verified" if manifest["buildDigest"] == stage["buildDigest"] else "drifted"
                )
            except (OSError, ValueError):
                local_status = "invalid"
    info = {
        "date": stage["date"],
        "buildDigest": stage["buildDigest"],
        "fileCount": stage["fileCount"],
        "totalBytes": stage["totalBytes"],
        "commitSha": stage.get("commitSha"),
        "localVerified": stage["localVerified"],
        "urlVerified": stage["urlVerified"],
        "localStatus": local_status,
        "hasTargetDir": has_target,
        "targetDir": None if shareable else raw_target,
        "hasUrl": has_url,
        "url": None if shareable else raw_url,
    }
    if stage_name == "production":
        info["previewDigest"] = stage["previewDigest"]
    return info


def evaluate_deploy_status(
    slug,
    record,
    *,
    root=None,
    source_dir=None,
    commit_sha=None,
    check_local=False,
    shareable=False,
    require_promotion_ready=False,
    record_file=None,
):
    """Build a deterministic read-only deployment status and optional source promotion preflight."""
    if check_local and shareable:
        raise ValueError("--check-local cannot be combined with --shareable.")
    if commit_sha is not None and source_dir is None:
        raise ValueError("--commit requires --source.")
    if require_promotion_ready and source_dir is None:
        raise ValueError("--require-promotion-ready requires --source.")
    if commit_sha is not None:
        validate_commit_sha(commit_sha)

    if record is None:
        configured = False
        preview_info = None
        prod_info = None
        pending_handoff = None
        recorded_match = False
        in_sync = False
        state = "unconfigured"
    else:
        configured = True
        preview_info = _build_stage_status(
            record.get("preview"), "preview", root=root, check_local=check_local, shareable=shareable
        )
        prod_info = _build_stage_status(
            record.get("production"), "production", root=root, check_local=check_local, shareable=shareable
        )
        pending = record.get("pendingHandoff")
        pending_handoff = pending.get("stage") if isinstance(pending, dict) else None
        recorded_match = bool(
            preview_info is not None
            and prod_info is not None
            and preview_info["buildDigest"] == prod_info["buildDigest"]
        )
        in_sync = bool(
            recorded_match
            and preview_info["localStatus"] == prod_info["localStatus"] == "verified"
        )
        local_statuses = [
            item["localStatus"] for item in (preview_info, prod_info) if item is not None
        ]
        if pending_handoff is not None:
            state = "recovery-pending"
        elif "invalid" in local_statuses:
            state = "invalid"
        elif "drifted" in local_statuses:
            state = "drifted"
        elif in_sync:
            state = "in-sync"
        elif prod_info is not None and recorded_match:
            state = "recorded-match"
        else:
            state = "promotion-pending"

    ok = state not in ("recovery-pending", "invalid", "drifted")

    source_info = None
    if source_dir is not None:
        source_path = Path(source_dir)
        check_path_ancestors(
            source_path,
            f"Static site source directory must not pass through a symlink: {source_path}",
        )
        if root is not None:
            ensure_outside_workspace(Path(root), source_path, "source directory")
        manifest = build_manifest(source_path)
        blockers = []
        if preview_info is None:
            blockers.append("No verified preview is recorded in DEPLOY.json; run deploy-preview first.")
        else:
            if pending_handoff is not None:
                blockers.append(f"Interrupted {pending_handoff} deploy handoff is pending recovery.")
            if manifest["buildDigest"] != preview_info["buildDigest"]:
                blockers.append("Source build digest differs from the recorded preview digest.")
            if (
                commit_sha is not None
                and preview_info["commitSha"] is not None
                and commit_sha != preview_info["commitSha"]
            ):
                blockers.append("Supplied commit SHA differs from the recorded preview commit SHA.")
            if preview_info["hasTargetDir"]:
                if not check_local:
                    blockers.append(
                        "Recorded local preview directory was not inspected "
                        "(pass --check-local to verify promotion readiness)."
                    )
                elif preview_info["localStatus"] != "verified":
                    blockers.append(
                        f"Recorded local preview directory failed verification ({preview_info['localStatus']})."
                    )
                else:
                    preview_raw = record["preview"]["targetDir"]
                    if paths_overlap(source_path, Path(preview_raw)):
                        blockers.append("Source build directory overlaps the recorded preview target directory.")
            if prod_info is not None and prod_info["hasTargetDir"]:
                if not check_local:
                    blockers.append(
                        "Recorded local production directory was not inspected "
                        "(pass --check-local to verify promotion readiness)."
                    )
                elif prod_info["localStatus"] in ("drifted", "invalid"):
                    blockers.append(
                        f"Recorded local production directory failed verification ({prod_info['localStatus']})."
                    )
                else:
                    prod_raw = record["production"]["targetDir"]
                    if paths_overlap(source_path, Path(prod_raw)):
                        blockers.append("Source build directory overlaps the recorded production target directory.")
        promotion_ready = len(blockers) == 0
        if require_promotion_ready and not promotion_ready:
            ok = False
        source_info = {
            "sourceDir": None if shareable else str(source_path.resolve()),
            "buildDigest": manifest["buildDigest"],
            "fileCount": manifest["fileCount"],
            "totalBytes": manifest["totalBytes"],
            "commitSha": commit_sha,
            "matchesPreview": bool(
                preview_info is not None and manifest["buildDigest"] == preview_info["buildDigest"]
            ),
            "matchesProduction": bool(
                prod_info is not None and manifest["buildDigest"] == prod_info["buildDigest"]
            ),
            "promotionReady": promotion_ready,
            "localPromoteEligible": bool(
                preview_info is not None and preview_info["localVerified"] and promotion_ready
            ),
            "promotionBlockers": blockers,
        }

    relative_record = f"10 Projects/{slug}/DEPLOY.json"
    return {
        "ok": ok,
        "project": slug,
        "configured": configured,
        "state": state,
        "shareable": shareable,
        "localChecked": check_local,
        "recordFile": relative_record if (shareable or record_file is None) else str(record_file),
        "recordedDigestsMatch": recorded_match,
        "inSync": in_sync,
        "pendingHandoff": pending_handoff,
        "preview": preview_info,
        "production": prod_info,
        "source": source_info,
    }


def format_deploy_status_text(status):
    lines = [f"Deploy status ({status['project']}): {status['state']}"]
    if not status["configured"]:
        lines.append(f"- Record: none ({status['recordFile']} not present)")
    else:
        lines.append(f"- Record: {status['recordFile']}")
        if status["pendingHandoff"] is not None:
            lines.append(f"- Pending handoff recovery: {status['pendingHandoff']}")
        for label, key in (("Preview", "preview"), ("Production", "production")):
            stage = status[key]
            if stage is None:
                lines.append(f"- {label}: not recorded")
                continue
            commit_note = f", commit={stage['commitSha'][:12]}" if stage["commitSha"] else ""
            lines.append(
                f"- {label}: {stage['buildDigest']} "
                f"(date={stage['date']}, files={stage['fileCount']}, bytes={stage['totalBytes']}, "
                f"local={stage['localStatus']}, urlVerified={stage['urlVerified']}{commit_note})"
            )
            if not status["shareable"] and stage["targetDir"] is not None:
                lines.append(f"  targetDir: {stage['targetDir']}")
            if not status["shareable"] and stage["url"] is not None:
                lines.append(f"  url: {stage['url']}")
    source = status["source"]
    if source is not None:
        lines.append(
            f"- Source build: {source['buildDigest']} "
            f"(files={source['fileCount']}, bytes={source['totalBytes']}, "
            f"matchesPreview={source['matchesPreview']}, matchesProduction={source['matchesProduction']}, "
            f"promotionReady={source['promotionReady']})"
        )
        for blocker in source["promotionBlockers"]:
            lines.append(f"- Promotion blocker: {blocker}")
    return "\n".join(lines)
