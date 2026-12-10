"""Deterministic release checksum manifests, archive integrity checks, and OpenSSH signature verification."""

from __future__ import annotations

import base64
import csv
from contextlib import contextmanager
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from typing import BinaryIO, Callable
import unicodedata
import zipfile

import deploy

MANIFEST_FILENAME = "SHA256SUMS"
SIGNATURE_FILENAME = "SHA256SUMS.ssig"
DEFAULT_NAMESPACE = "aiwa-release-v1"
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_SIGNATURE_BYTES = 64 * 1024
MAX_ALLOWED_SIGNERS_BYTES = 256 * 1024
MAX_SIGNING_KEY_BYTES = 64 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000

SUPPORTED_SSH_KEY_TYPES = frozenset(
    {
        "ssh-ed25519",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
        "ssh-rsa",
        "sk-ssh-ed25519@openssh.com",
        "sk-ecdsa-sha2-nistp256@openssh.com",
    }
)
NAMESPACE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$", re.ASCII)
ARTIFACT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.(?:whl|tar\.gz|tgz|zip)$", re.ASCII)
MANIFEST_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([^\r\n]+)$", re.ASCII)
WHEEL_FILENAME_RE = re.compile(
    r"^(?P<dist>[A-Za-z0-9](?:[A-Za-z0-9._]*[A-Za-z0-9])?)-(?P<ver>[A-Za-z0-9][A-Za-z0-9._!+]*)"
    r"(?:-[0-9][A-Za-z0-9._]*)?-[A-Za-z0-9._]+-[A-Za-z0-9._]+-[A-Za-z0-9._]+\.whl$",
    re.ASCII,
)
SSHSIG_PEM_HEADER = "-----BEGIN SSH SIGNATURE-----"
SSHSIG_PEM_FOOTER = "-----END SSH SIGNATURE-----"


def _normalize_pep427_token(value: str) -> str:
    return re.sub(r"[-_.]+", "_", value).lower()


def _check_path_ancestors(path: Path) -> None:
    candidate = Path(path)
    raw = candidate if candidate.is_absolute() else (Path.cwd() / candidate)
    if any(parent.is_symlink() for parent in (candidate, *candidate.absolute().parents)):
        raise ValueError("Selected path must not pass through a symlink.")
    if raw.parts:
        accum = Path(raw.parts[0])
        if accum.is_symlink():
            raise ValueError("Selected path must not pass through a symlink.")
        for part in raw.parts[1:]:
            accum = accum / part
            if accum.is_symlink():
                raise ValueError("Selected path must not pass through a symlink.")


def _open_regular_file_nofollow(path: Path, label: str) -> tuple[BinaryIO, int]:
    _check_path_ancestors(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(path, flags)
    except OSError:
        raise ValueError(f"Select a regular {label} file.") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Select a regular {label} file.")
        return os.fdopen(fd, "rb"), st.st_size
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _read_regular_file_bytes(path: Path, *, max_bytes: int, label: str) -> bytes:
    handle, _ = _open_regular_file_nofollow(path, label)
    with handle:
        data = handle.read(max_bytes + 1)
    if not data or len(data) > max_bytes:
        raise ValueError(f"{label} must be non-empty and at most {max_bytes} bytes.")
    return data


def validate_namespace(value: str) -> str:
    if not isinstance(value, str) or not NAMESPACE_RE.fullmatch(value):
        raise ValueError(
            "Use a lowercase ASCII signature namespace (1-64 characters: a-z, 0-9, '.', '_', '-')."
        )
    return value


def validate_signer_identity(value: str) -> str:
    if (
        not isinstance(value, str)
        or not (1 <= len(value) <= 254)
        or value.startswith("-")
        or any(
            ch.isspace()
            or ch in {",", "*", "?", "!"}
            or unicodedata.category(ch) in {"Cc", "Zl", "Zp", "Cs"}
            for ch in value
        )
    ):
        raise ValueError(
            "Use an explicit single-line signer identity without whitespace, wildcards, negation, commas, or leading '-'."
        )
    return value


def _validate_artifact_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or ".." in name
        or not ARTIFACT_NAME_RE.fullmatch(name)
    ):
        raise ValueError(f"Unsupported or invalid release artifact filename: {name!r}")
    return name


def _validate_archive_member_path(raw_name: str, archive_name: str) -> PurePosixPath:
    if (
        not raw_name
        or raw_name.startswith("/")
        or raw_name.endswith("//")
        or "\\" in raw_name
        or any(unicodedata.category(ch) in {"Cc", "Zl", "Zp", "Cs"} for ch in raw_name)
    ):
        raise ValueError(f"Unsafe member path {raw_name!r} inside archive {archive_name}.")
    stripped = raw_name[:-1] if raw_name.endswith("/") else raw_name
    if not stripped or "//" in stripped:
        raise ValueError(f"Unsafe non-canonical member path {raw_name!r} inside archive {archive_name}.")
    pure = PurePosixPath(stripped)
    if (
        not pure.parts
        or ":" in pure.parts[0]
        or any(part in ("", ".", "..") for part in pure.parts)
        or pure.as_posix() != stripped
    ):
        raise ValueError(f"Unsafe relative path {raw_name!r} inside archive {archive_name}.")
    return pure


def _verify_zip_or_wheel_stream(fileobj: BinaryIO, archive_name: str) -> None:
    is_wheel = archive_name.lower().endswith(".whl")
    try:
        with zipfile.ZipFile(fileobj, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise ValueError(f"Release archive is empty: {archive_name}")
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"Release archive exceeds maximum member limit ({MAX_ARCHIVE_MEMBERS}): {archive_name}")

            file_members: list[str] = []
            info_by_name: dict[str, zipfile.ZipInfo] = {}
            seen_norm: set[str] = set()
            declared_total = 0

            for info in infos:
                pure = _validate_archive_member_path(info.filename, archive_name)
                norm = pure.as_posix()
                if norm in seen_norm:
                    raise ValueError(f"Duplicate archive entry {info.filename!r} in {archive_name}.")
                seen_norm.add(norm)
                mode = (info.external_attr >> 16) & 0o170000
                if mode and stat.S_ISLNK(mode):
                    raise ValueError(f"Release archive must not contain symlinks: {archive_name}")
                if mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                    raise ValueError(f"Release archive contains non-regular member {info.filename!r}: {archive_name}")
                if info.file_size < 0:
                    raise ValueError(f"Invalid member size for {info.filename!r} in {archive_name}.")
                declared_total += info.file_size
                if declared_total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    raise ValueError(f"Release archive exceeds uncompressed size budget: {archive_name}")
                if info.is_dir():
                    if info.file_size != 0:
                        raise ValueError(f"Directory entry {info.filename!r} must have zero payload in {archive_name}.")
                else:
                    file_members.append(info.filename)
                    info_by_name[info.filename] = info

            if not file_members:
                raise ValueError(f"Release archive contains no regular files: {archive_name}")

            total_read = 0
            if not is_wheel:
                for member in file_members:
                    member_read = 0
                    with zf.open(member, "r") as stream:
                        while True:
                            chunk = stream.read(65536)
                            if not chunk:
                                break
                            member_read += len(chunk)
                            total_read += len(chunk)
                            if total_read > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                                raise ValueError(f"Release archive exceeds uncompressed size budget: {archive_name}")
                    if member_read != info_by_name[member].file_size:
                        raise ValueError(f"Archive member size mismatch for {member!r} in {archive_name}.")
                return

            wheel_match = WHEEL_FILENAME_RE.fullmatch(archive_name)
            if wheel_match is None:
                raise ValueError(f"Invalid PEP 427 wheel filename: {archive_name}")
            expected_dist_norm = _normalize_pep427_token(wheel_match.group("dist"))
            expected_ver_norm = _normalize_pep427_token(wheel_match.group("ver"))

            records = [m for m in file_members if m.endswith(".dist-info/RECORD") and len(PurePosixPath(m).parts) == 2]
            wheels = [m for m in file_members if m.endswith(".dist-info/WHEEL") and len(PurePosixPath(m).parts) == 2]
            metadatas = [m for m in file_members if m.endswith(".dist-info/METADATA") and len(PurePosixPath(m).parts) == 2]
            if len(records) != 1 or len(wheels) != 1 or len(metadatas) != 1:
                raise ValueError(
                    f"Wheel archive must contain exactly one .dist-info/RECORD, WHEEL, and METADATA: {archive_name}"
                )
            record_name = records[0]
            dist_info_dir = PurePosixPath(record_name).parts[0]
            if PurePosixPath(wheels[0]).parts[0] != dist_info_dir or PurePosixPath(metadatas[0]).parts[0] != dist_info_dir:
                raise ValueError(f"Wheel .dist-info metadata directory mismatch in {archive_name}.")
            dist_info_stem = dist_info_dir[: -len(".dist-info")]
            if "-" not in dist_info_stem:
                raise ValueError(f"Malformed .dist-info directory name {dist_info_dir!r} in {archive_name}.")
            di_dist, di_ver = dist_info_stem.rsplit("-", 1)
            if (
                _normalize_pep427_token(di_dist) != expected_dist_norm
                or _normalize_pep427_token(di_ver) != expected_ver_norm
            ):
                raise ValueError(
                    f"Wheel filename {archive_name} does not match internal metadata directory {dist_info_dir!r}."
                )

            if info_by_name[record_name].file_size > MAX_MANIFEST_BYTES:
                raise ValueError(f"Wheel RECORD exceeds size limit in {archive_name}.")
            with zf.open(record_name, "r") as rec_stream:
                record_raw = rec_stream.read(MAX_MANIFEST_BYTES + 1)
            if len(record_raw) > MAX_MANIFEST_BYTES or len(record_raw) != info_by_name[record_name].file_size:
                raise ValueError(f"Wheel RECORD size mismatch in {archive_name}.")
            total_read += len(record_raw)

            try:
                record_text = record_raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError(f"Wheel RECORD is not valid UTF-8 in {archive_name}.") from None

            rows = list(csv.reader(io.StringIO(record_text)))
            recorded_paths: list[str] = []
            seen_recorded: set[str] = set()
            member_set = set(file_members)
            for row in rows:
                if len(row) != 3:
                    raise ValueError(f"Malformed wheel RECORD row in {archive_name}.")
                row_path, row_hash, row_size = row
                _validate_archive_member_path(row_path, archive_name)
                if row_path in seen_recorded:
                    raise ValueError(f"Duplicate wheel RECORD entry {row_path!r} in {archive_name}.")
                seen_recorded.add(row_path)
                recorded_paths.append(row_path)
                if row_path not in member_set:
                    raise ValueError(f"Wheel RECORD references missing member {row_path!r} in {archive_name}.")
                if row_path == record_name:
                    if row_hash != "" or row_size != "":
                        raise ValueError(f"Wheel RECORD self-entry must have empty hash and size in {archive_name}.")
                    continue
                is_ascii_decimal = row_size == "0" or (
                    row_size.isascii() and row_size.isdigit() and not row_size.startswith("0")
                )
                if not row_hash.startswith("sha256=") or not is_ascii_decimal:
                    raise ValueError(
                        f"Wheel RECORD entry {row_path!r} requires sha256 digest and byte size in {archive_name}."
                    )
                expected_size = int(row_size)
                digest = hashlib.sha256()
                actual_size = 0
                with zf.open(row_path, "r") as member_stream:
                    while True:
                        chunk = member_stream.read(65536)
                        if not chunk:
                            break
                        digest.update(chunk)
                        actual_size += len(chunk)
                        total_read += len(chunk)
                        if total_read > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                            raise ValueError(f"Wheel archive exceeds uncompressed size budget: {archive_name}")
                expected_hash = (
                    "sha256="
                    + base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode("ascii")
                )
                if (
                    row_hash != expected_hash
                    or actual_size != expected_size
                    or actual_size != info_by_name[row_path].file_size
                ):
                    raise ValueError(f"Wheel RECORD digest or size mismatch for {row_path!r} in {archive_name}.")

            if set(recorded_paths) != member_set:
                raise ValueError(f"Wheel archive contains unrecorded file(s) in {archive_name}.")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError) as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"Invalid or corrupt zip/wheel archive: {archive_name}") from None


def _verify_tar_gz_stream(fileobj: BinaryIO, archive_name: str) -> None:
    try:
        with tarfile.open(fileobj=fileobj, mode="r:gz") as tf:
            member_count = 0
            regular_count = 0
            total_read = 0
            seen_members: set[str] = set()
            seen_dirs: set[str] = set()
            for member in tf:
                member_count += 1
                if member_count > MAX_ARCHIVE_MEMBERS:
                    raise ValueError(
                        f"Release archive exceeds maximum member limit ({MAX_ARCHIVE_MEMBERS}): {archive_name}"
                    )
                pure = _validate_archive_member_path(member.name, archive_name)
                norm = pure.as_posix()
                if member.isfile():
                    if norm in seen_members or norm in seen_dirs:
                        raise ValueError(f"Duplicate or colliding member {norm!r} inside archive {archive_name}.")
                    seen_members.add(norm)
                    if member.size < 0 or total_read + member.size > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        raise ValueError(f"Release archive exceeds uncompressed size budget: {archive_name}")
                    regular_count += 1
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        raise ValueError(f"Unable to read member {norm!r} inside archive {archive_name}.")
                    read_bytes = 0
                    with extracted:
                        while True:
                            chunk = extracted.read(65536)
                            if not chunk:
                                break
                            read_bytes += len(chunk)
                            total_read += len(chunk)
                            if total_read > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                                raise ValueError(f"Release archive exceeds uncompressed size budget: {archive_name}")
                    if read_bytes != member.size:
                        raise ValueError(f"Truncated member {norm!r} inside archive {archive_name}.")
                elif member.isdir():
                    if norm in seen_members:
                        raise ValueError(f"Directory collides with file member {norm!r} inside archive {archive_name}.")
                    seen_dirs.add(norm)
                    continue
                else:
                    raise ValueError(f"Release tarball must contain only regular files and directories: {archive_name}")
            if member_count == 0:
                raise ValueError(f"Release archive is empty: {archive_name}")
            if regular_count == 0:
                raise ValueError(f"Release archive contains no regular files: {archive_name}")
    except (tarfile.TarError, EOFError, OSError) as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"Invalid or corrupt tar.gz archive: {archive_name}") from None


def _inspect_and_hash_artifact(
    path: Path,
    *,
    expected_sha256: str | None = None,
    expected_inode: tuple[int, int] | None = None,
) -> tuple[str, int]:
    name = _validate_artifact_name(path.name)
    lower = name.lower()
    if not lower.endswith((".whl", ".zip", ".tar.gz", ".tgz")):
        raise ValueError(f"Unsupported release artifact type: {name}")

    handle, st_size = _open_regular_file_nofollow(path, f"release artifact {name}")
    with handle:
        open_st = os.fstat(handle.fileno())
        if expected_inode is not None and (open_st.st_dev, open_st.st_ino) != expected_inode:
            raise ValueError(f"Release artifact {name} was replaced on disk during verification.")
        if st_size <= 0 or st_size > MAX_ARTIFACT_BYTES:
            raise ValueError(f"Release artifact {name} must be non-empty and at most {MAX_ARTIFACT_BYTES} bytes.")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total > MAX_ARTIFACT_BYTES:
                raise ValueError(f"Release artifact {name} exceeds size limit ({MAX_ARTIFACT_BYTES} bytes).")
        if total == 0:
            raise ValueError(f"Release archive is empty: {name}")
        if total != st_size:
            raise ValueError(f"Release artifact {name} changed size while reading.")
        actual_sha = digest.hexdigest()
        if expected_sha256 is not None and actual_sha != expected_sha256:
            raise ValueError(f"SHA-256 mismatch for release artifact: {name}")

        handle.seek(0)
        if lower.endswith((".whl", ".zip")):
            _verify_zip_or_wheel_stream(handle, name)
        else:
            _verify_tar_gz_stream(handle, name)

        handle.seek(0)
        post_digest = hashlib.sha256()
        post_total = 0
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            post_digest.update(chunk)
            post_total += len(chunk)
            if post_total > MAX_ARTIFACT_BYTES:
                raise ValueError(f"Release artifact {name} exceeds size limit ({MAX_ARTIFACT_BYTES} bytes).")
        post_st = os.fstat(handle.fileno())
        if post_total != total or post_st.st_size != total or post_digest.hexdigest() != actual_sha:
            raise ValueError(f"Release artifact {name} changed on disk during verification.")
        return actual_sha, total


def verify_artifact_archive(path: Path) -> None:
    _inspect_and_hash_artifact(Path(path))


def _scan_dist_directory(dist_dir: Path) -> list[tuple[Path, tuple[int, int]]]:
    _check_path_ancestors(dist_dir)
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        raise ValueError("Distribution directory must be a real directory.")
    artifacts: list[tuple[Path, tuple[int, int]]] = []
    for entry in sorted(dist_dir.iterdir(), key=lambda p: p.name):
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            raise ValueError("Unable to inspect entry in distribution directory.") from None
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("Distribution directory must not contain symlinks.")
        if stat.S_ISDIR(st.st_mode):
            raise ValueError("Distribution directory must not contain subdirectories.")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Distribution directory must contain only regular files.")
        if entry.name in (MANIFEST_FILENAME, SIGNATURE_FILENAME):
            continue
        _validate_artifact_name(entry.name)
        artifacts.append((entry, (st.st_dev, st.st_ino)))
    return artifacts


def _split_allowed_signers_tokens(line: str, max_tokens: int = 4) -> list[str]:
    tokens: list[str] = []
    idx = 0
    length = len(line)
    while idx < length and len(tokens) < max_tokens:
        while idx < length and line[idx].isspace():
            idx += 1
        if idx >= length:
            break
        buf: list[str] = []
        in_quotes = False
        while idx < length:
            ch = line[idx]
            if ch == '"':
                in_quotes = not in_quotes
                buf.append(ch)
                idx += 1
            elif ch == "\\" and in_quotes and idx + 1 < length:
                buf.append(ch)
                buf.append(line[idx + 1])
                idx += 2
            elif ch.isspace() and not in_quotes:
                break
            else:
                buf.append(ch)
                idx += 1
        if in_quotes:
            raise ValueError("Unclosed double quote in allowed_signers entry.")
        tokens.append("".join(buf))
    return tokens


def _validate_allowed_signers_options(options_token: str) -> None:
    items: list[str] = []
    buf: list[str] = []
    in_quotes = False
    idx = 0
    while idx < len(options_token):
        ch = options_token[idx]
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            idx += 1
        elif ch == "\\" and in_quotes and idx + 1 < len(options_token):
            buf.append(ch)
            buf.append(options_token[idx + 1])
            idx += 2
        elif ch == "," and not in_quotes:
            items.append("".join(buf))
            buf = []
            idx += 1
        else:
            buf.append(ch)
            idx += 1
    if in_quotes:
        raise ValueError("Unclosed double quote in allowed_signers options.")
    items.append("".join(buf))
    for opt in items:
        opt_clean = opt.strip()
        if not opt_clean:
            raise ValueError("Empty option in allowed_signers entry.")
        opt_name = opt_clean.split("=", 1)[0].strip().lower()
        if opt_name == "cert-authority":
            raise ValueError("cert-authority entries are not permitted in allowed_signers; pin explicit signer keys.")


def _read_and_validate_allowed_signers(path: Path, signer_identity: str) -> bytes:
    raw = _read_regular_file_bytes(path, max_bytes=MAX_ALLOWED_SIGNERS_BYTES, label="allowed_signers")
    if b"\x00" in raw:
        raise ValueError("allowed_signers file must not contain NUL bytes.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("allowed_signers file must be valid UTF-8 text.") from None

    active_entries = 0
    matched_identity = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = _split_allowed_signers_tokens(stripped, max_tokens=4)
        if len(tokens) < 3:
            raise ValueError("Malformed entry in allowed_signers file.")
        principals_token = tokens[0]
        if '"' in principals_token or "*" in principals_token or "?" in principals_token or "!" in principals_token:
            raise ValueError("Wildcard or negated principals (and quoted principals) are not permitted in allowed_signers.")
        principals = principals_token.split(",")
        if any(not item for item in principals):
            raise ValueError("Empty principal pattern in allowed_signers.")
        for item in principals:
            validate_signer_identity(item)

        if tokens[1] in SUPPORTED_SSH_KEY_TYPES:
            key_type = tokens[1]
            key_b64 = tokens[2]
        else:
            if len(tokens) < 4:
                if tokens[1].endswith("-cert-v01@openssh.com"):
                    raise ValueError(
                        "OpenSSH certificate key types are not permitted in allowed_signers; pin explicit public keys."
                    )
                raise ValueError("Malformed or unsupported key type in allowed_signers file.")
            _validate_allowed_signers_options(tokens[1])
            key_type = tokens[2]
            key_b64 = tokens[3]

        if key_type.endswith("-cert-v01@openssh.com"):
            raise ValueError(
                "OpenSSH certificate key types are not permitted in allowed_signers; pin explicit public keys."
            )
        if key_type not in SUPPORTED_SSH_KEY_TYPES:
            raise ValueError(f"Unsupported SSH public key type in allowed_signers: {key_type}")
        try:
            decoded_key = base64.b64decode(key_b64.encode("ascii"), validate=True)
        except Exception:
            raise ValueError("Malformed base64 public key in allowed_signers file.") from None
        if not decoded_key:
            raise ValueError("Empty public key in allowed_signers file.")

        active_entries += 1
        if signer_identity in principals:
            matched_identity = True

    if active_entries == 0:
        raise ValueError("allowed_signers file contains no active signer entries.")
    if not matched_identity:
        raise ValueError("Signer identity is not authorized in allowed_signers.")
    return raw


def _validate_signature_armor(sig_bytes: bytes) -> bytes:
    if not sig_bytes or len(sig_bytes) > MAX_SIGNATURE_BYTES:
        raise ValueError("SHA256SUMS.ssig must be non-empty and at most 64 KiB.")
    if b"\x00" in sig_bytes:
        raise ValueError("SHA256SUMS.ssig must not contain NUL bytes.")
    try:
        sig_text = sig_bytes.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("SHA256SUMS.ssig must be valid ASCII OpenSSH signature armor.") from None
    lines = [line.strip() for line in sig_text.splitlines() if line.strip()]
    if len(lines) < 3 or lines[0] != SSHSIG_PEM_HEADER or lines[-1] != SSHSIG_PEM_FOOTER:
        raise ValueError("SHA256SUMS.ssig is not a valid OpenSSH armored signature.")
    return sig_bytes


def parse_sha256sums(manifest_bytes: bytes) -> list[tuple[str, str]]:
    if not manifest_bytes or len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise ValueError("SHA256SUMS must be non-empty and at most 1 MiB.")
    if b"\x00" in manifest_bytes or b"\r" in manifest_bytes:
        raise ValueError("SHA256SUMS must use canonical UTF-8 LF lines without CR or NUL bytes.")
    try:
        text = manifest_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("SHA256SUMS must be valid UTF-8 text.") from None
    if not text.endswith("\n"):
        raise ValueError("SHA256SUMS must end with a newline.")

    lines = text.splitlines()
    if not lines:
        raise ValueError("SHA256SUMS contains no artifact entries.")

    entries: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for line in lines:
        match = MANIFEST_LINE_RE.fullmatch(line)
        if not match:
            raise ValueError("Malformed line in SHA256SUMS; expected '<64-hex-sha256>  <artifact-filename>'.")
        digest_hex, filename = match.group(1), match.group(2)
        _validate_artifact_name(filename)
        if filename in seen_names:
            raise ValueError(f"Duplicate artifact entry in SHA256SUMS: {filename}")
        seen_names.add(filename)
        entries.append((filename, digest_hex))
    return entries


def _validate_private_signing_key_bytes(key_bytes: bytes) -> bytes:
    if b"\x00" in key_bytes:
        raise ValueError("OpenSSH private key must not contain NUL bytes.")
    try:
        header = key_bytes.splitlines()[0].strip().decode("ascii")
    except (IndexError, UnicodeDecodeError):
        raise ValueError("Select a valid PEM/OpenSSH private key file (not a public key).") from None
    if not (header.startswith("-----BEGIN ") and header.endswith("PRIVATE KEY-----")):
        raise ValueError("Select an OpenSSH private key file (public keys and ssh-agent fallback are not permitted).")
    return key_bytes


def _run_ssh_keygen(
    args: list[str], *, input_bytes: bytes | None = None, pass_fds: tuple[int, ...] = ()
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    for blocked_var in ("SSH_AUTH_SOCK", "SSH_ASKPASS", "DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(blocked_var, None)
    env["SSH_ASKPASS_REQUIRE"] = "never"
    env["LC_ALL"] = "C"
    try:
        return subprocess.run(
            ["ssh-keygen", *args],
            input=input_bytes,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            env=env,
            pass_fds=pass_fds,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        raise ValueError(
            "OpenSSH ssh-keygen is required for release signature operations; install OpenSSH 8.2+ and retry."
        ) from None


def _sign_manifest(manifest: Path, signing_key: Path, namespace: str) -> subprocess.CompletedProcess:
    handle, size = _open_regular_file_nofollow(signing_key, "OpenSSH private key")
    with handle:
        if not 0 < size <= MAX_SIGNING_KEY_BYTES:
            raise ValueError("Invalid private key file size.")
        _validate_private_signing_key_bytes(handle.read(MAX_SIGNING_KEY_BYTES + 1))
        handle.seek(0)
        fd = handle.fileno()
        initial = os.fstat(fd)
        if os.name != "posix":
            raise ValueError("Signing requires POSIX inherited file descriptors.")
        for directory in (Path("/dev/fd"), Path("/proc/self/fd")):
            key_path = directory / str(fd)
            if key_path.exists() and os.path.samestat(initial, key_path.stat()):
                break
        else:
            raise ValueError("Signing requires a descriptor filesystem for the pinned key.")
        result = _run_ssh_keygen(
            ["-q", "-Y", "sign", "-f", str(key_path), "-n", namespace, str(manifest)],
            pass_fds=(fd,),
        )
        current = os.fstat(fd)
        if (initial.st_mtime_ns, initial.st_ctime_ns, initial.st_size) != (
            current.st_mtime_ns, current.st_ctime_ns, current.st_size
        ):
            raise ValueError("Signing key changed while signing.")
        return result


def _verify_ssh_signature_bytes(
    manifest_bytes: bytes,
    sig_bytes: bytes,
    allowed_signers_bytes: bytes,
    signer_identity: str,
    namespace: str,
) -> None:
    _validate_signature_armor(sig_bytes)
    stage_dir = Path(tempfile.mkdtemp(prefix=".aiwa-relverify-"))
    try:
        staged_allowed = stage_dir / "allowed_signers"
        staged_sig = stage_dir / SIGNATURE_FILENAME
        staged_allowed.write_bytes(allowed_signers_bytes)
        staged_sig.write_bytes(sig_bytes)

        principals_proc = _run_ssh_keygen(
            [
                "-Y",
                "find-principals",
                "-f",
                str(staged_allowed),
                "-s",
                str(staged_sig),
            ]
        )
        if principals_proc.returncode != 0:
            raise ValueError("Release signature could not be matched to any authorized principal in allowed_signers.")
        matched_principals = [
            line.strip()
            for line in principals_proc.stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if signer_identity not in matched_principals:
            raise ValueError("Release signature principal does not match the required signer identity.")

        verify_proc = _run_ssh_keygen(
            [
                "-Y",
                "verify",
                "-f",
                str(staged_allowed),
                "-I",
                signer_identity,
                "-n",
                namespace,
                "-s",
                str(staged_sig),
            ],
            input_bytes=manifest_bytes,
        )
        if verify_proc.returncode != 0:
            raise ValueError("Release signature verification failed for SHA256SUMS.")
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _write_atomic_verified_bytes(
    dest: Path, data: bytes, *, on_replace: Callable[[], None] | None = None
) -> bool:
    if dest.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {dest.name}")
    if dest.exists():
        existing = _read_regular_file_bytes(dest, max_bytes=max(len(data), MAX_MANIFEST_BYTES), label=dest.name)
        if existing == data:
            return False
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644 if os.name == "posix" else 0o600)
        if dest.is_symlink():
            raise ValueError(f"Refusing to overwrite a symlink: {dest.name}")
        os.replace(tmp_path, dest)
        if on_replace is not None:
            on_replace()
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    readback = _read_regular_file_bytes(dest, max_bytes=max(len(data), MAX_MANIFEST_BYTES), label=dest.name)
    if readback != data:
        raise ValueError(f"Readback verification failed for {dest.name}.")
    return True


@contextmanager
def _release_producer_lock(dist_dir: Path):
    _check_path_ancestors(dist_dir)
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        raise ValueError("Distribution directory must be a real directory.")
    if os.name == "posix":
        import fcntl
        fd = os.open(dist_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
    else:
        from aiworkspace import checkout_registry_lock
        directory = dist_dir.resolve()
        with checkout_registry_lock(directory.parent / f".{directory.name}.aiwa-release.state"):
            yield


def build_release_manifest(
    dist_dir: Path,
    *,
    signing_key: Path | None = None,
    signer_identity: str | None = None,
    allowed_signers: Path | None = None,
    namespace: str = DEFAULT_NAMESPACE,
) -> dict[str, object]:
    dist_dir = Path(dist_dir)
    with _release_producer_lock(dist_dir):
        return _build_release_manifest_locked(
            dist_dir, signing_key=signing_key, signer_identity=signer_identity,
            allowed_signers=allowed_signers, namespace=namespace,
        )


def _build_release_manifest_locked(
    dist_dir: Path,
    *,
    signing_key: Path | None = None,
    signer_identity: str | None = None,
    allowed_signers: Path | None = None,
    namespace: str = DEFAULT_NAMESPACE,
) -> dict[str, object]:
    dist_dir = Path(dist_dir)
    clean_namespace = validate_namespace(namespace)

    if (signing_key is None) != (signer_identity is None):
        raise ValueError("Pass --signing-key and --signer-identity together when signing a release manifest.")
    if allowed_signers is not None and signing_key is None:
        raise ValueError("--allowed-signers requires --signing-key and --signer-identity during manifest generation.")

    clean_identity = validate_signer_identity(signer_identity) if signer_identity is not None else None
    _check_path_ancestors(dist_dir)
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        raise ValueError("Distribution directory must be a real directory.")

    if signing_key is not None:
        signing_key = Path(signing_key)
        if deploy.paths_overlap(dist_dir, signing_key):
            raise ValueError("Keep --signing-key outside the distribution directory.")
        _validate_private_signing_key_bytes(
            _read_regular_file_bytes(
                signing_key,
                max_bytes=MAX_SIGNING_KEY_BYTES,
                label="OpenSSH private key",
            )
        )

    allowed_signers_bytes: bytes | None = None
    if allowed_signers is not None:
        assert clean_identity is not None
        allowed_signers = Path(allowed_signers)
        if deploy.paths_overlap(dist_dir, allowed_signers):
            raise ValueError("Keep --allowed-signers outside the distribution directory.")
        allowed_signers_bytes = _read_and_validate_allowed_signers(allowed_signers, clean_identity)

    artifacts = _scan_dist_directory(dist_dir)
    if not artifacts:
        raise ValueError("Distribution directory contains no release artifacts (.whl, .tar.gz, .tgz, or .zip).")

    manifest_dest = dist_dir / MANIFEST_FILENAME
    sig_dest = dist_dir / SIGNATURE_FILENAME
    if signing_key is None and (sig_dest.exists() or sig_dest.is_symlink()):
        raise ValueError(
            "Refusing to write an unsigned manifest while SHA256SUMS.ssig is present; pass --signing-key or remove the stale signature."
        )

    artifact_records: list[dict[str, object]] = []
    manifest_lines: list[str] = []
    for artifact, inode in artifacts:
        digest_hex, byte_size = _inspect_and_hash_artifact(artifact, expected_inode=inode)
        artifact_records.append(
            {
                "name": artifact.name,
                "sha256": digest_hex,
                "bytes": byte_size,
            }
        )
        manifest_lines.append(f"{digest_hex}  {artifact.name}\n")

    manifest_bytes = "".join(manifest_lines).encode("utf-8")
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    if signing_key is None:
        updated = _write_atomic_verified_bytes(manifest_dest, manifest_bytes)
        return {
            "ok": True,
            "updated": updated,
            "signed": False,
            "verifiedSignature": False,
            "namespace": clean_namespace,
            "signerIdentity": None,
            "manifestFile": MANIFEST_FILENAME,
            "signatureFile": None,
            "manifestSha256": manifest_sha256,
            "artifactCount": len(artifact_records),
            "artifacts": artifact_records,
        }

    assert clean_identity is not None

    # Idempotent fast-path when existing manifest + verified signature already match
    if (
        allowed_signers_bytes is not None
        and manifest_dest.is_file()
        and not manifest_dest.is_symlink()
        and sig_dest.is_file()
        and not sig_dest.is_symlink()
    ):
        try:
            existing_manifest = _read_regular_file_bytes(
                manifest_dest, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME
            )
            existing_sig = _read_regular_file_bytes(
                sig_dest, max_bytes=MAX_SIGNATURE_BYTES, label=SIGNATURE_FILENAME
            )
            if existing_manifest == manifest_bytes:
                _verify_ssh_signature_bytes(
                    manifest_bytes,
                    existing_sig,
                    allowed_signers_bytes,
                    clean_identity,
                    clean_namespace,
                )
                return {
                    "ok": True,
                    "updated": False,
                    "signed": True,
                    "verifiedSignature": True,
                    "namespace": clean_namespace,
                    "signerIdentity": clean_identity,
                    "manifestFile": MANIFEST_FILENAME,
                    "signatureFile": SIGNATURE_FILENAME,
                    "manifestSha256": manifest_sha256,
                    "artifactCount": len(artifact_records),
                    "artifacts": artifact_records,
                }
        except ValueError:
            pass

    stage_dir = Path(tempfile.mkdtemp(prefix=".aiwa-relsign-"))
    try:
        stage_manifest = stage_dir / MANIFEST_FILENAME
        stage_manifest.write_bytes(manifest_bytes)
        sign_proc = _sign_manifest(stage_manifest, signing_key, clean_namespace)
        if sign_proc.returncode != 0:
            raise ValueError("OpenSSH signature generation failed; ensure the signing key is valid and unlocked.")
        stage_sig = stage_dir / f"{MANIFEST_FILENAME}.sig"
        if stage_sig.is_symlink() or not stage_sig.is_file():
            raise ValueError("OpenSSH signature generation did not produce a detached signature file.")
        sig_bytes = _validate_signature_armor(stage_sig.read_bytes())

        check_proc = _run_ssh_keygen(
            [
                "-Y",
                "check-novalidate",
                "-n",
                clean_namespace,
                "-s",
                str(stage_sig),
            ],
            input_bytes=manifest_bytes,
        )
        if check_proc.returncode != 0:
            raise ValueError("Generated detached signature failed structural validation.")

        if allowed_signers_bytes is not None:
            _verify_ssh_signature_bytes(
                manifest_bytes,
                sig_bytes,
                allowed_signers_bytes,
                clean_identity,
                clean_namespace,
            )
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    prev_manifest = (
        _read_regular_file_bytes(manifest_dest, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME)
        if manifest_dest.exists() and not manifest_dest.is_symlink()
        else None
    )
    prev_sig = (
        _read_regular_file_bytes(sig_dest, max_bytes=MAX_SIGNATURE_BYTES, label=SIGNATURE_FILENAME)
        if sig_dest.exists() and not sig_dest.is_symlink()
        else None
    )
    replaced = []
    try:
        manifest_updated = _write_atomic_verified_bytes(
            manifest_dest, manifest_bytes, on_replace=lambda: replaced.append((manifest_dest, prev_manifest))
        )
        sig_updated = _write_atomic_verified_bytes(
            sig_dest, sig_bytes, on_replace=lambda: replaced.append((sig_dest, prev_sig))
        )
        if allowed_signers is not None:
            verify_release_dist(
                dist_dir,
                allowed_signers=allowed_signers,
                signer_identity=clean_identity,
                namespace=clean_namespace,
            )
    except Exception as write_error:
        failed = []
        for dest, previous in reversed(replaced):
            try:
                if previous is None:
                    dest.unlink(missing_ok=True)
                else:
                    _write_atomic_verified_bytes(dest, previous)
            except (OSError, ValueError):
                failed.append(dest.name)
        if failed:
            raise ValueError("Release write failed; could not restore " + ", ".join(failed)) from write_error
        raise

    return {
        "ok": True,
        "updated": manifest_updated or sig_updated,
        "signed": True,
        "verifiedSignature": allowed_signers is not None,
        "namespace": clean_namespace,
        "signerIdentity": clean_identity,
        "manifestFile": MANIFEST_FILENAME,
        "signatureFile": SIGNATURE_FILENAME,
        "manifestSha256": manifest_sha256,
        "artifactCount": len(artifact_records),
        "artifacts": artifact_records,
    }


def verify_release_dist(
    dist_dir: Path,
    *,
    allowed_signers: Path,
    signer_identity: str,
    namespace: str = DEFAULT_NAMESPACE,
) -> dict[str, object]:
    dist_dir = Path(dist_dir)
    allowed_signers = Path(allowed_signers)
    clean_namespace = validate_namespace(namespace)
    clean_identity = validate_signer_identity(signer_identity)

    _check_path_ancestors(dist_dir)
    if dist_dir.is_symlink() or not dist_dir.is_dir():
        raise ValueError("Distribution directory must be a real directory.")
    if deploy.paths_overlap(dist_dir, allowed_signers):
        raise ValueError("Keep --allowed-signers outside the distribution directory.")
    dir_artifacts = _scan_dist_directory(dist_dir)
    allowed_signers_bytes = _read_and_validate_allowed_signers(allowed_signers, clean_identity)

    manifest_path = dist_dir / MANIFEST_FILENAME
    sig_path = dist_dir / SIGNATURE_FILENAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("Distribution directory is missing a regular SHA256SUMS file.")
    if sig_path.is_symlink() or not sig_path.is_file():
        raise ValueError("Distribution directory is missing a regular SHA256SUMS.ssig detached signature.")

    manifest_bytes = _read_regular_file_bytes(manifest_path, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME)
    sig_bytes = _read_regular_file_bytes(sig_path, max_bytes=MAX_SIGNATURE_BYTES, label=SIGNATURE_FILENAME)
    _verify_ssh_signature_bytes(
        manifest_bytes,
        sig_bytes,
        allowed_signers_bytes,
        clean_identity,
        clean_namespace,
    )

    entries = parse_sha256sums(manifest_bytes)
    expected_names = {name for name, _ in entries}
    inode_by_name = {item.name: inode for item, inode in dir_artifacts}
    actual_names = set(inode_by_name)

    missing = sorted(expected_names - actual_names)
    if missing:
        raise ValueError(f"Missing artifact(s) listed in SHA256SUMS: {', '.join(missing)}")
    extra = sorted(actual_names - expected_names)
    if extra:
        raise ValueError(f"Unlisted artifact(s) present in distribution directory: {', '.join(extra)}")

    verified_artifacts: list[dict[str, object]] = []
    for name, expected_sha in entries:
        artifact_path = dist_dir / name
        actual_sha, actual_bytes = _inspect_and_hash_artifact(
            artifact_path,
            expected_sha256=expected_sha,
            expected_inode=inode_by_name[name],
        )
        verified_artifacts.append(
            {
                "name": name,
                "sha256": actual_sha,
                "bytes": actual_bytes,
            }
        )

    return {
        "ok": True,
        "verified": True,
        "namespace": clean_namespace,
        "signerIdentity": clean_identity,
        "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "artifactCount": len(verified_artifacts),
        "artifacts": verified_artifacts,
    }
