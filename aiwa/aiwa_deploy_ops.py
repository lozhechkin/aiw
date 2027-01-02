"""Deploy preview/promote/status workflow operations for AIWA CLI."""

from contextlib import contextmanager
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
import tempfile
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

from . import aiworkspace as _aw
from .aiworkspace import (
    HANDOFF_KEYS,
    PROJECT_FILES,
    _parse_handoff_text,
    _select_target_project,
    _validate_workspace,
    _validate_workspace_layout,
    _write_handoff_archive,
    project_repository,
    project_slug,
    require_directory,
    require_file,
    template,
    validate_iso_date,
    write_verified_text,
)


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
        archived, _ = _aw._write_deploy_handoff(root, slug, handoff_content, explicit_date)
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


