"""Versioned multi-document skills mirror publisher, reader, and offline document adapter."""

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

import aiworkspace
import integrations
import markdown_docs
import skills_bundle

MIRROR_INDEX_SCHEMA_VERSION = 1
FIXTURE_STATE_SCHEMA_VERSION = 1
FIXTURE_ADAPTER_KIND = "offline-document-fixture"
DEFAULT_INDEX_DOC_ID = "skills-mirror-index"


class RevisionConflictError(ValueError):
    """Raised when a document's observed revision no longer matches on write."""

    def __init__(self, message, *, doc_id=None, expected_revision=None, actual_revision=None):
        super().__init__(message)
        self.doc_id = doc_id
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision


class DocumentNotFoundError(ValueError):
    """Raised when a requested document ID does not exist in the adapter."""


class MirrorUpdateInterruptedError(RuntimeError):
    """Raised when a mirror update stops intentionally before switching the index."""

    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def _validate_doc_id(doc_id):
    if not isinstance(doc_id, str) or not integrations.DOC_ID.fullmatch(doc_id):
        raise ValueError(f"Supply a valid document ID: {doc_id!r}")
    return doc_id


def _validate_doc_revision_token(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Supply a non-empty document revision token.")
    if any(c.isspace() or unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in value):
        raise ValueError("Document revision token cannot contain whitespace or control characters.")
    return value


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_utf8(text):
    data = text.encode("utf-8")
    return _sha256_bytes(data), len(data)


def _atomic_write_utf8(target_path, content):
    if target_path.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {target_path}")
    parent = target_path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError(f"Destination parent must be a real directory: {parent}")
    # Temporary writes must never appear in the committed list of documents.
    fixture = parent.parent if target_path.suffix == ".md" else parent
    stage = fixture / ".mirror-stage"
    if stage.is_symlink():
        raise ValueError("Invalid mirror staging directory.")
    stage.mkdir(exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".aiwa-tmp-", dir=str(stage))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(str(tmp_path), str(target_path))
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    with target_path.open("r", encoding="utf-8", newline="") as check_handle:
        if check_handle.read() != content:
            raise ValueError(f"Readback verification failed: {target_path}")


def _check_directory_ancestors(target_dir, label):
    for directory in (*reversed(target_dir.absolute().parents), target_dir):
        if directory.is_symlink():
            raise ValueError(f"{label} directory or parent cannot be a symlink: {directory}")
        if directory.exists() and not directory.is_dir():
            raise ValueError(f"{label} path is not a directory: {directory}")


class OfflineDocumentAdapter:
    """Deterministic local document fixture with opaque revisions and write accounting.

    Models document-level revision guards (`required_revision`) offline without network calls,
    Google Cloud credentials, or live Google Drive mounts.
    """

    def __init__(self, fixture_dir):
        self.fixture_dir = Path(fixture_dir)
        _check_directory_ancestors(self.fixture_dir, "Mirror fixture")
        self.state_file = self.fixture_dir / "state.json"
        self.docs_dir = self.fixture_dir / "documents"
        if self.fixture_dir.exists():
            with self._transaction():
                self._load_and_verify_layout()

    @contextmanager
    def _transaction(self, create=False):
        if not self.fixture_dir.exists() and not create:
            yield
            return
        if create:
            self.fixture_dir.mkdir(parents=True, exist_ok=True)
        _check_directory_ancestors(self.fixture_dir, "Mirror fixture")
        if os.name == "posix":
            import fcntl
            fd = os.open(self.fixture_dir, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self._recover_write()
                yield
            finally:
                os.close(fd)
        else:
            with aiworkspace.checkout_registry_lock(self.fixture_dir / ".mirror-state.json"):
                self._recover_write()
                yield

    def _recover_write(self):
        pending = self.fixture_dir / ".mirror-pending.json"
        if pending.is_symlink():
            raise ValueError("Invalid mirror transaction record.")
        if not pending.exists():
            return
        record = json.loads(pending.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("format") != "aiwa-mirror-write-v1":
            raise ValueError("Unrecognized mirror transaction record.")
        doc_id = _validate_doc_id(record["document"])
        doc = self.docs_dir / f"{doc_id}.md"
        if doc.is_symlink() or self.docs_dir.is_symlink() or self.state_file.is_symlink():
            raise ValueError("Invalid paths in mirror transaction.")
        state = json.loads(self.state_file.read_bytes()) if self.state_file.exists() else self._empty_state()
        current_meta = state["documents"].get(doc_id)
        previous, following = record["previous"], record["following"]
        if current_meta not in (previous, following):
            raise ValueError("Mirror transaction does not match the stored document revision.")
        actual = _sha256_bytes(doc.read_bytes()) if doc.exists() else None
        previous_hash = previous["sha256"] if previous else None
        if current_meta == previous:
            if actual == following["sha256"] and actual != previous_hash:
                if previous is None:
                    doc.unlink()
                elif _sha256_utf8(record["previousText"])[0] == previous_hash:
                    _atomic_write_utf8(doc, record["previousText"])
                else:
                    raise ValueError("Invalid previous document in mirror transaction.")
            elif actual != previous_hash:
                raise ValueError("Document was independently edited; preserving its contents.")
        elif actual != following["sha256"]:
            raise ValueError("Committed mirror document failed recovery verification.")
        pending.unlink()


    def _empty_state(self):
        return {
            "schemaVersion": FIXTURE_STATE_SCHEMA_VERSION,
            "adapter": FIXTURE_ADAPTER_KIND,
            "writeCount": 0,
            "sequence": 0,
            "documents": {},
        }

    def _load_and_verify_layout(self):
        if not self.fixture_dir.exists():
            return self._empty_state()
        if self.fixture_dir.is_symlink() or not self.fixture_dir.is_dir():
            raise ValueError(f"Expected a real mirror fixture directory: {self.fixture_dir}")
        entries = {entry.name for entry in self.fixture_dir.iterdir()}
        if ".mirror-stage" in entries:
            stage = self.fixture_dir / ".mirror-stage"
            if stage.is_symlink() or not stage.is_dir() or any(
                item.is_symlink() or not item.is_file() or not item.name.startswith(".aiwa-tmp-")
                for item in stage.iterdir()
            ):
                raise ValueError("Invalid mirror staging directory.")
            entries.remove(".mirror-stage")
        if os.name == "nt":
            entries.discard(".mirror-state.lock")
        if not entries or (entries == {"documents"} and not self.docs_dir.is_symlink()
                           and self.docs_dir.is_dir() and not any(self.docs_dir.iterdir())):
            return self._empty_state()
        if entries != {"state.json", "documents"}:
            raise ValueError(f"Mirror fixture contains unmanaged entries: {self.fixture_dir}")
        if self.state_file.is_symlink() or not self.state_file.is_file():
            raise ValueError(f"Missing or invalid mirror fixture state.json: {self.state_file}")
        if self.docs_dir.is_symlink() or not self.docs_dir.is_dir():
            raise ValueError(f"Missing or invalid mirror fixture documents directory: {self.docs_dir}")
        try:
            with self.state_file.open("r", encoding="utf-8", newline="") as handle:
                state = json.load(handle)
        except ValueError:
            raise ValueError(f"Invalid JSON in mirror fixture state: {self.state_file}") from None
        if (
            not isinstance(state, dict)
            or state.get("schemaVersion") != FIXTURE_STATE_SCHEMA_VERSION
            or state.get("adapter") != FIXTURE_ADAPTER_KIND
            or type(state.get("writeCount")) is not int
            or state["writeCount"] < 0
            or type(state.get("sequence")) is not int
            or state["sequence"] < 0
            or not isinstance(state.get("documents"), dict)
        ):
            raise ValueError(f"Unsupported mirror fixture state format: {self.state_file}")

        expected_files = set()
        for doc_id, meta in state["documents"].items():
            _validate_doc_id(doc_id)
            if not isinstance(meta, dict):
                raise ValueError(f"Invalid document metadata for {doc_id} in {self.state_file}")
            _validate_doc_revision_token(meta.get("revision"))
            sha = meta.get("sha256")
            size = meta.get("bytes")
            if not isinstance(sha, str) or not skills_bundle.SHA256_RE.fullmatch(sha):
                raise ValueError(f"Invalid SHA-256 for {doc_id} in {self.state_file}")
            if type(size) is not int or size < 0:
                raise ValueError(f"Invalid byte count for {doc_id} in {self.state_file}")
            expected_files.add(f"{doc_id}.md")

        for entry in self.docs_dir.iterdir():
            if entry.is_symlink() or not entry.is_file():
                raise ValueError(f"Symlink or non-regular entry in fixture documents: {entry}")
            if entry.name not in expected_files:
                raise ValueError(f"Unlisted document file in fixture documents: {entry.name}")
        return state

    @property
    def write_count(self):
        with self._transaction():
            return self._load_and_verify_layout()["writeCount"]

    def status(self):
        with self._transaction():
            state = self._load_and_verify_layout()
        docs = {
            doc_id: dict(meta)
            for doc_id, meta in sorted(state["documents"].items())
        }
        part_ids = sorted(doc_id for doc_id in docs if doc_id.startswith("part-"))
        return {
            "adapter": FIXTURE_ADAPTER_KIND,
            "fixtureDir": str(self.fixture_dir),
            "writeCount": state["writeCount"],
            "sequence": state["sequence"],
            "documentCount": len(docs),
            "partDocumentCount": len(part_ids),
            "partDocumentIds": part_ids,
            "documents": docs,
        }

    def get_document(self, doc_id):
        with self._transaction():
            return self._get_document(doc_id)

    def _get_document(self, doc_id):
        _validate_doc_id(doc_id)
        state = self._load_and_verify_layout()
        meta = state["documents"].get(doc_id)
        if meta is None:
            return None
        doc_path = self.docs_dir / f"{doc_id}.md"
        if doc_path.is_symlink() or not doc_path.is_file():
            raise ValueError(f"Document file missing or symlink in fixture: {doc_path}")
        raw_bytes = doc_path.read_bytes()
        actual_sha = _sha256_bytes(raw_bytes)
        if actual_sha != meta["sha256"] or len(raw_bytes) != meta["bytes"]:
            raise ValueError(
                f"Stored document {doc_id} failed integrity check: expected {meta['sha256']}, got {actual_sha}."
            )
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"Stored document {doc_id} is not valid UTF-8.") from None
        return {
            "document_id": doc_id,
            "revision": meta["revision"],
            "text": text,
        }

    def read_document(self, doc_id):
        snapshot = self.get_document(doc_id)
        if snapshot is None:
            raise DocumentNotFoundError(f"Document not found in offline fixture: {doc_id}")
        return snapshot

    def write_document(self, doc_id, text, required_revision=None):
        _validate_doc_id(doc_id)
        if not isinstance(text, str) or not text:
            raise ValueError("Document text must be a non-empty string.")
        if required_revision is not None:
            _validate_doc_revision_token(required_revision)

        _check_directory_ancestors(self.fixture_dir, "Mirror fixture")
        with self._transaction(create=True):
            return self._write_document(doc_id, text, required_revision)

    def _write_document(self, doc_id, text, required_revision):
        state = self._load_and_verify_layout()
        current = state["documents"].get(doc_id)

        if required_revision is None:
            if current is not None:
                raise RevisionConflictError(
                    f"Document {doc_id} already exists at revision {current['revision']}; refusing unguarded overwrite.",
                    doc_id=doc_id,
                    expected_revision=None,
                    actual_revision=current["revision"],
                )
        else:
            actual_rev = current["revision"] if current is not None else None
            if actual_rev != required_revision:
                raise RevisionConflictError(
                    f"Document {doc_id} revision changed (expected {required_revision}, found {actual_rev}); "
                    "re-read before retrying.",
                    doc_id=doc_id,
                    expected_revision=required_revision,
                    actual_revision=actual_rev,
                )

        self.docs_dir.mkdir(exist_ok=True)
        doc_sha, doc_bytes = _sha256_utf8(text)
        next_seq = state["sequence"] + 1
        next_rev = f"rev-{next_seq:04d}-{doc_sha[:12]}"
        doc_path = self.docs_dir / f"{doc_id}.md"
        previous = self._get_document(doc_id)
        previous_text = previous["text"] if previous else None

        new_documents = dict(state["documents"])
        new_documents[doc_id] = {
            "revision": next_rev,
            "sha256": doc_sha,
            "bytes": doc_bytes,
        }
        new_state = {
            "schemaVersion": FIXTURE_STATE_SCHEMA_VERSION,
            "adapter": FIXTURE_ADAPTER_KIND,
            "writeCount": state["writeCount"] + 1,
            "sequence": next_seq,
            "documents": dict(sorted(new_documents.items())),
        }
        pending = self.fixture_dir / ".mirror-pending.json"
        transaction = {"format": "aiwa-mirror-write-v1", "document": doc_id,
                       "previous": current, "following": new_documents[doc_id], "previousText": previous_text}
        _atomic_write_utf8(pending, json.dumps(transaction))
        try:
            _atomic_write_utf8(doc_path, text)
            _atomic_write_utf8(self.state_file, json.dumps(new_state, indent=2) + "\n")
        finally:
            self._recover_write()
        verified = self._get_document(doc_id)
        if verified["revision"] != next_rev or verified["text"] != text:
            raise ValueError(f"Document write readback mismatch for {doc_id}.")
        return {"document_id": doc_id, "revision": next_rev, "verified": True}

    def append_document(self, doc_id, required_revision, text):
        _validate_doc_id(doc_id)
        _validate_doc_revision_token(required_revision)
        if not isinstance(text, str) or not text.strip() or any(
            (ord(c) < 32 and c not in "\n\t") or 0xE000 <= ord(c) <= 0xF8FF for c in text
        ):
            raise ValueError("Append non-empty plain text without unsupported control characters.")
        before = self.read_document(doc_id)
        if before["revision"] != required_revision:
            raise RevisionConflictError(
                f"Document {doc_id} revision changed (expected {required_revision}, found {before['revision']}); "
                "re-read before appending.",
                doc_id=doc_id,
                expected_revision=required_revision,
                actual_revision=before["revision"],
            )
        base = before["text"][:-1] if before["text"].endswith("\n") else before["text"]
        addition = "\n" + text.rstrip("\n") + "\n"
        return self.write_document(doc_id, base + addition, required_revision=required_revision)


def _validate_manifest_skills(manifest):
    files_map = manifest.get("files")
    skills_list = manifest.get("skills")
    if not isinstance(skills_list, list) or not skills_list:
        raise ValueError("Skills bundle manifest must include a non-empty skills list.")
    seen_skills = set()
    skill_names = []
    union_files = set()
    for skill in skills_list:
        if not isinstance(skill, dict):
            raise ValueError("Invalid skill entry in skills bundle manifest.")
        sname = skill.get("name")
        if not isinstance(sname, str) or not skills_bundle.SKILL_NAME_RE.fullmatch(sname):
            raise ValueError(f"Invalid skill name in skills bundle manifest: {sname!r}")
        if sname in seen_skills:
            raise ValueError(f"Duplicate skill entry in skills bundle manifest: {sname}")
        seen_skills.add(sname)
        skill_names.append(sname)
        expected_entry = f"{sname}/SKILL.md"
        if skill.get("entry") != expected_entry or expected_entry not in files_map:
            raise ValueError(f"Skill entry must match {expected_entry} in bundle manifest.")
        sfiles = skill.get("files")
        if not isinstance(sfiles, list) or not sfiles or any(not isinstance(item, str) for item in sfiles):
            raise ValueError(f"Skill {sname} must list its files in bundle manifest.")
        if len(sfiles) != len(set(sfiles)):
            raise ValueError(f"Duplicate file path in manifest skills record for {sname}.")
        if sfiles != sorted(sfiles):
            raise ValueError(f"Skill {sname} files list in bundle manifest must be sorted.")
        prefix = f"{sname}/"
        for rel in sfiles:
            if any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} or c == "`" for c in rel):
                raise ValueError(f"Unsupported character in relative bundle path: {rel!r}")
            skills_bundle._validate_rel_posix_path(rel)
            if not rel.startswith(prefix) or rel not in files_map:
                raise ValueError(f"Invalid or unlisted file {rel!r} in manifest skills record for {sname}.")
        if expected_entry not in sfiles:
            raise ValueError(f"Skill {sname} manifest files list must include {expected_entry}.")
        union_files.update(sfiles)
    if skill_names != sorted(skill_names):
        raise ValueError("Skills bundle manifest skills list must be sorted by skill name.")
    if union_files != set(files_map):
        raise ValueError("Skills bundle manifest skills list does not match files map.")


def compute_part_doc_id(rel_path, file_sha256):
    skills_bundle._validate_rel_posix_path(rel_path)
    if not isinstance(file_sha256, str) or not skills_bundle.SHA256_RE.fullmatch(file_sha256):
        raise ValueError(f"Invalid SHA-256 for {rel_path}: {file_sha256!r}")
    digest = hashlib.sha256(f"{rel_path}\0{file_sha256}".encode("utf-8")).hexdigest()
    return f"part-{digest}"


def render_part_document(skill_name, rel_path, raw_bytes, expected_sha256):
    if not skills_bundle.SKILL_NAME_RE.fullmatch(skill_name):
        raise ValueError(f"Invalid skill name: {skill_name!r}")
    parts = skills_bundle._validate_rel_posix_path(rel_path)
    if parts[0] != skill_name or "`" in rel_path:
        raise ValueError(f"Invalid relative path {rel_path!r} for skill {skill_name!r}")
    actual_sha = _sha256_bytes(raw_bytes)
    if actual_sha != expected_sha256:
        raise ValueError(f"Part content SHA-256 mismatch for {rel_path}: expected {expected_sha256}, got {actual_sha}")

    size = len(raw_bytes)
    lines = [
        f"# Skills Mirror Part: `{rel_path}`",
        "",
        f"- **Skill:** `{skill_name}`",
        f"- **File:** `{rel_path}`",
        f"- **Bytes:** {size}",
        f"- **SHA-256:** `{expected_sha256}`",
    ]
    try:
        decoded = raw_bytes.decode("utf-8")
        use_utf8 = "\r" not in decoded
    except UnicodeDecodeError:
        decoded = None
        use_utf8 = False

    if use_utf8:
        trailing_newlines = len(decoded) - len(decoded.rstrip("\n"))
        body = decoded.rstrip("\n")
        fence = skills_bundle._safe_markdown_fence(body)
        lang = "markdown" if rel_path.lower().endswith(".md") else ""
        lines.append("- **Encoding:** `utf-8`")
        lines.append(f"- **Trailing newlines:** {trailing_newlines}")
        lines.extend(["", f"### File: `{rel_path}` (`sha256:{expected_sha256}`)", ""])
        lines.append(f"{fence}{lang}")
        if body:
            lines.append(body)
        lines.append(fence)
    else:
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        lines.append("- **Encoding:** `base64`")
        lines.append("- **Trailing newlines:** 0")
        lines.extend(["", f"### File: `{rel_path}` (`sha256:{expected_sha256}`)", ""])
        lines.append("```base64")
        for idx in range(0, len(encoded), 76):
            lines.append(encoded[idx:idx + 76])
        lines.append("```")

    return "\n".join(lines) + "\n"


def parse_and_verify_part_document(part_text, expected_skill=None, expected_rel=None, expected_bytes=None, expected_sha256=None):
    if not isinstance(part_text, str) or not part_text.endswith("\n"):
        raise ValueError("Part document must be non-empty UTF-8 text ending with a newline.")
    raw_lines = part_text[:-1].split("\n")
    if len(raw_lines) < 9:
        raise ValueError("Part document is truncated or malformed.")

    fields = {}
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        if line.startswith("### File: "):
            break
        if line.startswith("- **") and ":** " in line:
            key, val = line[4:].split(":** ", 1)
            fields[key.strip()] = val.strip()
        idx += 1
    else:
        raise ValueError("Part document is missing its file content section.")

    def unquote_code(val, name):
        if not (isinstance(val, str) and len(val) >= 2 and val.startswith("`") and val.endswith("`")):
            raise ValueError(f"Invalid {name} field in part document.")
        return val[1:-1]

    skill_name = unquote_code(fields.get("Skill"), "Skill")
    rel_path = unquote_code(fields.get("File"), "File")
    sha256_hex = unquote_code(fields.get("SHA-256"), "SHA-256")
    encoding = unquote_code(fields.get("Encoding"), "Encoding")
    try:
        byte_count = int(fields.get("Bytes", ""))
        trailing_newlines = int(fields.get("Trailing newlines", ""))
    except ValueError:
        raise ValueError("Invalid numeric metadata in part document.") from None

    if byte_count < 0 or trailing_newlines < 0:
        raise ValueError("Negative byte or newline count in part document.")
    if not skills_bundle.SKILL_NAME_RE.fullmatch(skill_name):
        raise ValueError(f"Invalid skill name in part document: {skill_name!r}")
    path_parts = skills_bundle._validate_rel_posix_path(rel_path)
    if path_parts[0] != skill_name or "`" in rel_path:
        raise ValueError(f"Mismatched skill/file path in part document: {rel_path!r}")
    if not skills_bundle.SHA256_RE.fullmatch(sha256_hex):
        raise ValueError("Invalid SHA-256 in part document.")

    expected_heading = f"### File: `{rel_path}` (`sha256:{sha256_hex}`)"
    if raw_lines[idx] != expected_heading:
        raise ValueError("Part document file heading does not match metadata.")
    if idx + 2 >= len(raw_lines) or raw_lines[idx + 1] != "":
        raise ValueError("Part document is missing blank line before code fence.")

    open_line = raw_lines[idx + 2]
    fence_match = re.match(r"^(`{3,})(.*)$", open_line)
    if not fence_match:
        raise ValueError("Part document is missing opening code fence.")
    fence = fence_match.group(1)
    if raw_lines[-1] != fence:
        raise ValueError("Part document is missing matching closing code fence.")
    inner_lines = raw_lines[idx + 3:-1]
    if any(line.startswith(fence) and not line.lstrip("`").strip() for line in inner_lines):
        raise ValueError("Unescaped closing fence inside part document body.")

    if encoding == "utf-8":
        body = "\n".join(inner_lines)
        reconstructed_text = body + ("\n" * trailing_newlines)
        raw_bytes = reconstructed_text.encode("utf-8")
    elif encoding == "base64":
        try:
            raw_bytes = base64.b64decode("".join(inner_lines), validate=True)
        except ValueError:
            raise ValueError("Invalid base64 payload in part document.") from None
    else:
        raise ValueError(f"Unsupported encoding in part document: {encoding!r}")

    actual_sha = _sha256_bytes(raw_bytes)
    if len(raw_bytes) != byte_count or actual_sha != sha256_hex:
        raise ValueError(
            f"Extracted content verification failed for {rel_path}: "
            f"expected {byte_count} bytes / {sha256_hex}, got {len(raw_bytes)} bytes / {actual_sha}."
        )

    if expected_skill is not None and skill_name != expected_skill:
        raise ValueError(f"Part skill mismatch: expected {expected_skill}, got {skill_name}")
    if expected_rel is not None and rel_path != expected_rel:
        raise ValueError(f"Part path mismatch: expected {expected_rel}, got {rel_path}")
    if expected_bytes is not None and len(raw_bytes) != expected_bytes:
        raise ValueError(f"Part byte count mismatch for {rel_path}: expected {expected_bytes}, got {len(raw_bytes)}")
    if expected_sha256 is not None and actual_sha != expected_sha256:
        raise ValueError(f"Part SHA-256 mismatch for {rel_path}: expected {expected_sha256}, got {actual_sha}")

    part_sha, _ = _sha256_utf8(part_text)
    return {
        "skill": skill_name,
        "file": rel_path,
        "bytes": len(raw_bytes),
        "sha256": actual_sha,
        "partSha256": part_sha,
        "encoding": encoding,
        "rawBytes": raw_bytes,
    }


def render_index_document(revision, bundle_digest, mirror_digest, skill_count, part_rows):
    clean_rev = skills_bundle._validate_revision(revision)
    if "`" in clean_rev:
        raise ValueError("Mirror revision label cannot contain backticks.")
    for label, digest in (("bundleDigest", bundle_digest), ("mirrorDigest", mirror_digest)):
        if not isinstance(digest, str) or not skills_bundle.SHA256_RE.fullmatch(digest):
            raise ValueError(f"Invalid {label} in mirror index.")
    lines = [
        "# Portable AIWA Skills Mirror Index",
        "",
        f"- **Schema version:** `{MIRROR_INDEX_SCHEMA_VERSION}`",
        f"- **Revision:** `{clean_rev}`",
        f"- **Bundle digest:** `{bundle_digest}`",
        f"- **Single-file mirror digest:** `{mirror_digest}`",
        f"- **Skills:** {skill_count}",
        f"- **Files:** {len(part_rows)}",
        "",
        "## Versioned parts",
        "",
        "| Skill | File | Bytes | SHA-256 | Part ID | Part SHA-256 |",
        "| --- | --- | ---: | --- | --- | --- |",
    ]
    for row in part_rows:
        esc = markdown_docs.escape_markdown_table_cell
        lines.append(
            f"| {esc('`' + row['skill'] + '`')} "
            f"| {esc('`' + row['file'] + '`')} "
            f"| {row['bytes']} "
            f"| `{row['sha256']}` "
            f"| `{row['partId']}` "
            f"| `{row['partSha256']}` |"
        )
    return "\n".join(lines) + "\n"


def _strip_code_span(cell, field_name):
    if not (isinstance(cell, str) and len(cell) >= 2 and cell.startswith("`") and cell.endswith("`")):
        raise ValueError(f"Expected backtick-quoted {field_name} in mirror index.")
    return cell[1:-1]


def parse_index_document(index_text):
    if not isinstance(index_text, str) or not index_text:
        raise ValueError("Mirror index document is empty.")
    lines = index_text.splitlines()
    if not lines or lines[0].strip() != "# Portable AIWA Skills Mirror Index":
        raise ValueError("Document is not a Portable AIWA Skills Mirror Index.")

    fields = {}
    fence_char = None
    fence_len = 0
    for raw_line in lines[1:]:
        line = re.sub(r"^ {0,3}", "", raw_line)
        if fence_char is not None:
            if line.startswith(fence_char * fence_len) and not line.lstrip(fence_char).strip(" \t"):
                fence_char = None
                fence_len = 0
            continue
        fence_match = re.match(r"^(`{3,}|~{3,})", line)
        if fence_match:
            marker = fence_match.group(1)
            if marker[0] != "`" or "`" not in line[len(marker):]:
                fence_char = marker[0]
                fence_len = len(marker)
                continue
        if raw_line.strip() == "## Versioned parts":
            break
        if raw_line.startswith("- **") and ":** " in raw_line:
            key, val = raw_line[4:].split(":** ", 1)
            if key in fields:
                raise ValueError(f"Duplicate metadata key in mirror index: {key}")
            fields[key] = val.strip()

    schema_str = _strip_code_span(fields.get("Schema version"), "Schema version")
    if schema_str != str(MIRROR_INDEX_SCHEMA_VERSION):
        raise ValueError(f"Unsupported mirror index schema version: {schema_str!r}")
    revision = skills_bundle._validate_revision(_strip_code_span(fields.get("Revision"), "Revision"))
    bundle_digest = _strip_code_span(fields.get("Bundle digest"), "Bundle digest")
    mirror_digest = _strip_code_span(fields.get("Single-file mirror digest"), "Single-file mirror digest")
    if not skills_bundle.SHA256_RE.fullmatch(bundle_digest) or not skills_bundle.SHA256_RE.fullmatch(mirror_digest):
        raise ValueError("Invalid digest in mirror index metadata.")
    try:
        skill_count = int(fields.get("Skills", ""))
        file_count = int(fields.get("Files", ""))
    except ValueError:
        raise ValueError("Invalid skill or file count in mirror index metadata.") from None
    if skill_count < 1 or file_count < 1:
        raise ValueError("Mirror index must declare at least one skill and one file.")

    expected_header = ("skill", "file", "bytes", "sha-256", "part id", "part sha-256")
    matched_table = None
    for table in markdown_docs.iter_markdown_tables(index_text):
        if len(table) < 2 or not markdown_docs.is_table_delimiter_row(table[1], 6):
            continue
        header_norm = tuple(" ".join(c.lower().split()) for c in table[0])
        if header_norm == expected_header:
            if matched_table is not None:
                raise ValueError("Mirror index contains multiple versioned parts tables.")
            matched_table = table

    if matched_table is None:
        raise ValueError("Mirror index does not contain a valid Versioned parts table.")

    part_rows = []
    seen_files = set()
    skills_files = {}
    for cells in matched_table[2:]:
        if len(cells) != 6:
            raise ValueError("Malformed row in mirror index Versioned parts table.")
        skill_name = _strip_code_span(cells[0], "Skill")
        rel_file = _strip_code_span(cells[1], "File")
        try:
            byte_count = int(cells[2])
        except ValueError:
            raise ValueError(f"Invalid byte count in mirror index for {rel_file!r}") from None
        file_sha = _strip_code_span(cells[3], "SHA-256")
        part_id = _strip_code_span(cells[4], "Part ID")
        part_sha = _strip_code_span(cells[5], "Part SHA-256")

        if not skills_bundle.SKILL_NAME_RE.fullmatch(skill_name):
            raise ValueError(f"Invalid skill name in mirror index: {skill_name!r}")
        rel_parts = skills_bundle._validate_rel_posix_path(rel_file)
        if rel_parts[0] != skill_name or "`" in rel_file:
            raise ValueError(f"Skill/path mismatch in mirror index: {skill_name!r} vs {rel_file!r}")
        if rel_file in seen_files:
            raise ValueError(f"Duplicate file entry in mirror index: {rel_file}")
        seen_files.add(rel_file)
        if byte_count < 0:
            raise ValueError(f"Negative byte count in mirror index for {rel_file}")
        if not skills_bundle.SHA256_RE.fullmatch(file_sha) or not skills_bundle.SHA256_RE.fullmatch(part_sha):
            raise ValueError(f"Invalid SHA-256 in mirror index row for {rel_file}")
        _validate_doc_id(part_id)
        expected_part_id = compute_part_doc_id(rel_file, file_sha)
        if part_id != expected_part_id:
            raise ValueError(f"Part ID mismatch for {rel_file}: expected {expected_part_id}, got {part_id}")

        skills_files.setdefault(skill_name, []).append(rel_file)
        part_rows.append({
            "skill": skill_name,
            "file": rel_file,
            "bytes": byte_count,
            "sha256": file_sha,
            "partId": part_id,
            "partSha256": part_sha,
        })

    if len(part_rows) != file_count:
        raise ValueError(f"Mirror index file count mismatch: metadata says {file_count}, table has {len(part_rows)}.")
    if len(skills_files) != skill_count:
        raise ValueError(
            f"Mirror index skill count mismatch: metadata says {skill_count}, table has {len(skills_files)}."
        )
    for skill_name, sfiles in sorted(skills_files.items()):
        entry = f"{skill_name}/SKILL.md"
        if entry not in sfiles:
            raise ValueError(f"Mirror index is incomplete: missing {entry}.")

    sorted_rows = sorted(part_rows, key=lambda row: (row["skill"], row["file"]))
    canonical = render_index_document(revision, bundle_digest, mirror_digest, skill_count, sorted_rows)
    return {
        "revision": revision,
        "bundleDigest": bundle_digest,
        "mirrorDigest": mirror_digest,
        "skillCount": skill_count,
        "fileCount": file_count,
        "parts": part_rows,
        "canonical": index_text == canonical,
        "canonicalText": canonical,
    }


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


if __name__ == "__main__":
    raise SystemExit(main())
