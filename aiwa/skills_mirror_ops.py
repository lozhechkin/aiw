"""Read, verify, publish, and CLI operations for portable skills mirror."""

from contextlib import contextmanager
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import unicodedata
from . import aiworkspace
from . import integrations
from . import markdown_docs
from . import skills_bundle

from . import skills_mirror as _skills_mirror
from .skills_mirror import (
    DEFAULT_INDEX_DOC_ID,
    MirrorUpdateInterruptedError,
    OfflineDocumentAdapter,
    RevisionConflictError,
    _sha256_utf8,
    _validate_doc_id,
    _validate_doc_revision_token,
    _validate_manifest_skills,
    compute_part_doc_id,
    parse_and_verify_part_document,
    parse_index_document,
    render_index_document,
    render_part_document,
)


def _reconstruct_single_file_mirror(revision, bundle_digest, skills_files, extracted_files):
    lines = [
        "# Portable AIWA Skills Mirror",
        "",
        f"- **Revision:** `{revision}`",
        f"- **Bundle digest:** `{bundle_digest}`",
        f"- **Skills:** {len(skills_files)}",
        f"- **Files:** {len(extracted_files)}",
        "",
        "## Bundle manifest",
        "",
        "| Skill | File | Bytes | SHA-256 |",
        "| --- | --- | ---: | --- |",
    ]
    for skill_name in sorted(skills_files):
        for rel in sorted(skills_files[skill_name]):
            info = extracted_files[rel]
            lines.append(f"| `{skill_name}` | `{rel}` | {info['bytes']} | `{info['sha256']}` |")

    for skill_name in sorted(skills_files):
        lines.extend(["", f"## Skill: `{skill_name}`"])
        entry = f"{skill_name}/SKILL.md"
        ordered = [entry] + [rel for rel in sorted(skills_files[skill_name]) if rel != entry]
        for rel in ordered:
            info = extracted_files[rel]
            raw_bytes = info["rawBytes"]
            lines.extend(["", f"### File: `{rel}` (`sha256:{info['sha256']}`)", ""])
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                lines.append(f"Binary resource ({info['bytes']} bytes, SHA-256 `{info['sha256']}`).")
                continue
            fence = skills_bundle._safe_markdown_fence(text)
            lang = "markdown" if rel.lower().endswith(".md") else ""
            lines.append(f"{fence}{lang}")
            lines.append(text.rstrip("\n"))
            lines.append(fence)
    return "\n".join(lines) + "\n"


def _verify_index_and_parts(adapter, index_text):
    parsed = parse_index_document(index_text)
    extracted_files = {}
    files_manifest_for_digest = {}
    skills_files = {}
    verified_parts = []

    for row in parsed["parts"]:
        part_snap = adapter.read_document(row["partId"])
        actual_part_sha, _ = _sha256_utf8(part_snap["text"])
        if actual_part_sha != row["partSha256"]:
            raise ValueError(
                f"Part document {row['partId']} SHA-256 mismatch: "
                f"index expects {row['partSha256']}, got {actual_part_sha}."
            )
        verified_part = parse_and_verify_part_document(
            part_snap["text"],
            expected_skill=row["skill"],
            expected_rel=row["file"],
            expected_bytes=row["bytes"],
            expected_sha256=row["sha256"],
        )
        raw_bytes = verified_part["rawBytes"]
        try:
            text_or_none = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text_or_none = None
        extracted_files[row["file"]] = {
            "skill": row["skill"],
            "bytes": verified_part["bytes"],
            "sha256": verified_part["sha256"],
            "partId": row["partId"],
            "partRevision": part_snap["revision"],
            "partSha256": actual_part_sha,
            "encoding": verified_part["encoding"],
            "rawBytes": raw_bytes,
            "text": text_or_none,
        }
        files_manifest_for_digest[row["file"]] = {
            "bytes": verified_part["bytes"],
            "sha256": verified_part["sha256"],
        }
        skills_files.setdefault(row["skill"], []).append(row["file"])
        verified_parts.append({
            "skill": row["skill"],
            "file": row["file"],
            "bytes": verified_part["bytes"],
            "sha256": verified_part["sha256"],
            "partId": row["partId"],
            "partRevision": part_snap["revision"],
            "partSha256": actual_part_sha,
        })

    recomputed_bundle_digest = skills_bundle._compute_bundle_digest(files_manifest_for_digest)
    if recomputed_bundle_digest != parsed["bundleDigest"]:
        raise ValueError(
            f"Mirror bundle digest mismatch: index declares {parsed['bundleDigest']}, "
            f"recomputed {recomputed_bundle_digest}."
        )

    reconstructed_mirror = _reconstruct_single_file_mirror(
        parsed["revision"], parsed["bundleDigest"], skills_files, extracted_files
    )
    recomputed_mirror_digest, _ = _sha256_utf8(reconstructed_mirror)
    if recomputed_mirror_digest != parsed["mirrorDigest"]:
        raise ValueError(
            f"Single-file mirror digest mismatch: index declares {parsed['mirrorDigest']}, "
            f"recomputed {recomputed_mirror_digest}."
        )

    public_files = {
        rel: {
            "skill": meta["skill"],
            "bytes": meta["bytes"],
            "sha256": meta["sha256"],
            "partId": meta["partId"],
            "partRevision": meta["partRevision"],
            "partSha256": meta["partSha256"],
            "encoding": meta["encoding"],
            "text": meta["text"],
            "contentBase64": base64.b64encode(meta["rawBytes"]).decode("ascii") if meta["text"] is None else None,
        }
        for rel, meta in sorted(extracted_files.items())
    }
    return parsed, verified_parts, public_files, reconstructed_mirror


def read_skills_mirror(adapter, index_doc_id=DEFAULT_INDEX_DOC_ID):
    """Independently read the stable mirror index and verify every referenced immutable part."""
    _validate_doc_id(index_doc_id)
    writes_before = adapter.write_count
    index_snap = adapter.read_document(index_doc_id)
    parsed, verified_parts, public_files, reconstructed_mirror = _verify_index_and_parts(
        adapter, index_snap["text"]
    )
    index_sha, _ = _sha256_utf8(index_snap["text"])
    return {
        "verified": True,
        "indexDocumentId": index_doc_id,
        "indexDocumentRevision": index_snap["revision"],
        "indexDocumentSha256": index_sha,
        "indexText": index_snap["text"],
        "canonicalIndex": parsed["canonical"],
        "revision": parsed["revision"],
        "bundleDigest": parsed["bundleDigest"],
        "mirrorDigest": parsed["mirrorDigest"],
        "skillCount": parsed["skillCount"],
        "fileCount": parsed["fileCount"],
        "parts": verified_parts,
        "files": public_files,
        "renderedMirror": reconstructed_mirror,
        "writesObserved": adapter.write_count - writes_before,
        "cumulativeAdapterWrites": adapter.write_count,
    }


def _build_candidate_mirror_plan(bundle_dir):
    manifest = skills_bundle.verify_skills_bundle(Path(bundle_dir))
    _validate_manifest_skills(manifest)
    mirror_meta, _ = skills_bundle.render_skills_mirror(Path(bundle_dir))
    files_root = Path(bundle_dir) / "files"

    part_specs = []
    part_rows = []
    for skill in sorted(manifest["skills"], key=lambda item: item["name"]):
        skill_name = skill["name"]
        ordered_files = sorted(skill["files"])
        for rel in ordered_files:
            meta = manifest["files"][rel]
            raw_bytes = (files_root / PurePosixPath(rel)).read_bytes()
            part_id = compute_part_doc_id(rel, meta["sha256"])
            part_text = render_part_document(skill_name, rel, raw_bytes, meta["sha256"])
            part_sha, _ = _sha256_utf8(part_text)
            row = {
                "skill": skill_name,
                "file": rel,
                "bytes": meta["bytes"],
                "sha256": meta["sha256"],
                "partId": part_id,
                "partSha256": part_sha,
            }
            part_rows.append(row)
            part_specs.append(dict(row, partText=part_text))

    index_text = render_index_document(
        manifest["revision"],
        manifest["bundleDigest"],
        mirror_meta["mirrorDigest"],
        len(manifest["skills"]),
        part_rows,
    )
    return manifest, mirror_meta, part_specs, index_text


def publish_skills_mirror(
    bundle_dir,
    adapter,
    index_doc_id=DEFAULT_INDEX_DOC_ID,
    *,
    expected_index_revision=None,
    interrupt_before_index_switch=False,
    before_index_switch=None,
):
    """Publish or update a versioned skills mirror with immutable parts and a revision-guarded index."""
    _validate_doc_id(index_doc_id)
    if expected_index_revision is not None:
        _validate_doc_revision_token(expected_index_revision)

    writes_before = adapter.write_count
    manifest, mirror_meta, part_specs, expected_index_text = _build_candidate_mirror_plan(bundle_dir)
    fixture_dir = getattr(adapter, "fixture_dir", None)
    if fixture_dir is not None and skills_bundle._paths_overlap(Path(bundle_dir), Path(fixture_dir)):
        raise ValueError("Mirror fixture directory must not overlap the source bundle directory.")

    current_index = adapter.get_document(index_doc_id)
    observed_index_revision = current_index["revision"] if current_index is not None else None

    if expected_index_revision is not None:
        if observed_index_revision != expected_index_revision:
            raise RevisionConflictError(
                f"Index document {index_doc_id} revision mismatch on read "
                f"(expected {expected_index_revision}, found {observed_index_revision}).",
                doc_id=index_doc_id,
                expected_revision=expected_index_revision,
                actual_revision=observed_index_revision,
            )
    elif current_index is not None:
        try:
            parsed_existing = parse_index_document(current_index["text"])
        except ValueError as exc:
            raise RevisionConflictError(
                f"Index document {index_doc_id} contains non-canonical or unmanaged content at revision "
                f"{observed_index_revision}; preserving document ({exc}).",
                doc_id=index_doc_id,
                expected_revision=None,
                actual_revision=observed_index_revision,
            ) from None
        if not parsed_existing["canonical"]:
            raise RevisionConflictError(
                f"Index document {index_doc_id} at revision {observed_index_revision} contains manual edits; "
                "preserving edits (pass --expected-index-revision to replace explicitly).",
                doc_id=index_doc_id,
                expected_revision=None,
                actual_revision=observed_index_revision,
            )

    # Idempotency check: if the current index already matches B, verify B's complete readback and perform zero writes.
    if (
        current_index is not None
        and current_index["text"] == expected_index_text
        and not interrupt_before_index_switch
        and before_index_switch is None
    ):
        verified_current = read_skills_mirror(adapter, index_doc_id=index_doc_id)
        return {
            "updated": False,
            "revision": manifest["revision"],
            "bundleDigest": manifest["bundleDigest"],
            "mirrorDigest": mirror_meta["mirrorDigest"],
            "indexDocumentId": index_doc_id,
            "observedIndexRevision": observed_index_revision,
            "indexDocumentRevision": verified_current["indexDocumentRevision"],
            "createdParts": [],
            "reusedParts": [spec["file"] for spec in part_specs],
            "partWrites": 0,
            "indexWrites": 0,
            "publisherWrites": 0,
            "adapterWritesDelta": adapter.write_count - writes_before,
            "cumulativeAdapterWrites": adapter.write_count,
        }

    part_writes = 0
    created_parts = []
    reused_parts = []

    for spec in part_specs:
        existing_part = adapter.get_document(spec["partId"])
        if existing_part is not None:
            if existing_part["text"] != spec["partText"]:
                raise ValueError(
                    f"Existing immutable part {spec['partId']} for {spec['file']} failed content verification."
                )
            parse_and_verify_part_document(
                existing_part["text"],
                expected_skill=spec["skill"],
                expected_rel=spec["file"],
                expected_bytes=spec["bytes"],
                expected_sha256=spec["sha256"],
            )
            reused_parts.append(spec["file"])
            continue

        adapter.write_document(spec["partId"], spec["partText"], required_revision=None)
        part_writes += 1
        created_parts.append(spec["file"])

    # Independently read back and verify the complete target version BEFORE switching the index.
    _verify_index_and_parts(adapter, expected_index_text)

    if interrupt_before_index_switch:
        details = {
            "status": "interrupted_before_index_switch",
            "updated": False,
            "revision": manifest["revision"],
            "bundleDigest": manifest["bundleDigest"],
            "mirrorDigest": mirror_meta["mirrorDigest"],
            "indexDocumentId": index_doc_id,
            "observedIndexRevision": observed_index_revision,
            "createdParts": created_parts,
            "reusedParts": reused_parts,
            "partWrites": part_writes,
            "indexWrites": 0,
            "publisherWrites": part_writes,
            "adapterWritesDelta": adapter.write_count - writes_before,
            "cumulativeAdapterWrites": adapter.write_count,
        }
        raise MirrorUpdateInterruptedError(
            f"Interrupted mirror update for revision {manifest['revision']} before switching index {index_doc_id}.",
            details,
        )

    if before_index_switch is not None:
        before_index_switch(adapter, index_doc_id, observed_index_revision)

    write_res = adapter.write_document(
        index_doc_id,
        expected_index_text,
        required_revision=observed_index_revision,
    )
    index_writes = 1

    verified_after = read_skills_mirror(adapter, index_doc_id=index_doc_id)
    if (
        verified_after["indexDocumentRevision"] != write_res["revision"]
        or verified_after["revision"] != manifest["revision"]
        or verified_after["bundleDigest"] != manifest["bundleDigest"]
    ):
        raise ValueError("Mirror index switch readback verification failed.")

    return {
        "updated": True,
        "revision": manifest["revision"],
        "bundleDigest": manifest["bundleDigest"],
        "mirrorDigest": mirror_meta["mirrorDigest"],
        "indexDocumentId": index_doc_id,
        "observedIndexRevision": observed_index_revision,
        "indexDocumentRevision": verified_after["indexDocumentRevision"],
        "createdParts": created_parts,
        "reusedParts": reused_parts,
        "partWrites": part_writes,
        "indexWrites": index_writes,
        "publisherWrites": part_writes + index_writes,
        "adapterWritesDelta": adapter.write_count - writes_before,
        "cumulativeAdapterWrites": adapter.write_count,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    pub = sub.add_parser(
        "publish",
        help="publish or update a verified skills bundle into an offline document mirror fixture",
    )
    pub.add_argument("bundle", type=Path, help="verified portable skills bundle directory")
    pub.add_argument("fixture", type=Path, help="offline document adapter fixture directory")
    pub.add_argument("--index-id", default=DEFAULT_INDEX_DOC_ID, help="stable index document ID")
    pub.add_argument("--expected-index-revision", help="explicit expected index document revision")
    pub.add_argument(
        "--interrupt-before-index-switch",
        action="store_true",
        help="stage and read-verify versioned parts, then abort before switching the index",
    )
    pub.add_argument(
        "--simulate-concurrent-index-edit",
        metavar="NOTE",
        help="simulate a concurrent edit to the index document between initial read and index switch",
    )
    pub.add_argument("--json", action="store_true")

    rd = sub.add_parser(
        "read",
        help="independently read and verify the complete mirror version from the index document",
    )
    rd.add_argument("fixture", type=Path, help="offline document adapter fixture directory")
    rd.add_argument("--index-id", default=DEFAULT_INDEX_DOC_ID, help="stable index document ID")
    rd.add_argument("--json", action="store_true")

    st = sub.add_parser("status", help="inspect offline document fixture write counts and stored documents")
    st.add_argument("fixture", type=Path, help="offline document adapter fixture directory")
    st.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    adapter = None
    writes_before = 0
    simulated_writes = 0
    try:
        adapter = OfflineDocumentAdapter(args.fixture.expanduser())
        writes_before = adapter.write_count

        if args.command == "status":
            info = adapter.status()
            if args.json:
                print(json.dumps(info, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Fixture {info['fixtureDir']}: writes={info['writeCount']} "
                    f"docs={info['documentCount']} parts={info['partDocumentCount']}"
                )
            return 0

        if args.command == "read":
            snapshot = read_skills_mirror(adapter, index_doc_id=args.index_id)
            if args.json:
                payload = dict(snapshot)
                payload.pop("renderedMirror", None)
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(snapshot["renderedMirror"], end="")
            return 0

        if args.command == "publish":
            hook = None
            simulated_note = args.simulate_concurrent_index_edit
            if simulated_note is not None:
                if not simulated_note.strip() or any(
                    (ord(c) < 32 and c not in "\n\t") or 0xE000 <= ord(c) <= 0xF8FF for c in simulated_note
                ):
                    raise ValueError("Simulate non-empty plain text without unsupported control characters.")

                def hook(adp, idx_id, obs_rev):
                    nonlocal simulated_writes
                    if obs_rev is None:
                        adp.write_document(idx_id, simulated_note.rstrip("\n") + "\n", required_revision=None)
                    else:
                        adp.append_document(idx_id, obs_rev, simulated_note)
                    simulated_writes += 1

            result = publish_skills_mirror(
                args.bundle.expanduser(),
                adapter,
                index_doc_id=args.index_id,
                expected_index_revision=args.expected_index_revision,
                interrupt_before_index_switch=args.interrupt_before_index_switch,
                before_index_switch=hook,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Mirror {'updated' if result['updated'] else 'already current'}: "
                    f"revision={result['revision']} bundleDigest={result['bundleDigest']} "
                    f"partWrites={result['partWrites']} indexWrites={result['indexWrites']} "
                    f"publisherWrites={result['publisherWrites']}"
                )
            return 0
    except MirrorUpdateInterruptedError as exc:
        if getattr(args, "json", False):
            print(json.dumps(exc.details, indent=2, ensure_ascii=False))
        print(f"SkillsMirror: {exc}", file=sys.stderr)
        return 1
    except RevisionConflictError as exc:
        if getattr(args, "json", False) and adapter is not None:
            current = adapter.get_document(exc.doc_id) if exc.doc_id else None
            delta = adapter.write_count - writes_before
            conflict_payload = {
                "status": "revision_conflict",
                "error": str(exc),
                "indexDocumentId": exc.doc_id,
                "expectedRevision": exc.expected_revision,
                "actualRevision": current["revision"] if current is not None else exc.actual_revision,
                "indexWrites": 0,
                "publisherWrites": max(0, delta - simulated_writes),
                "simulatedConcurrentWrites": simulated_writes,
                "adapterWritesDelta": delta,
                "cumulativeAdapterWrites": adapter.write_count,
            }
            print(json.dumps(conflict_payload, indent=2, ensure_ascii=False))
        print(f"SkillsMirror: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"SkillsMirror: {exc}", file=sys.stderr)
        return 1
    return 0


