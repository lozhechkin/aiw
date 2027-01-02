"""Signing, atomic write, build, and verification operations for release_dist."""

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
from . import deploy

from . import release_dist as _release_dist
from .release_dist import (
    DEFAULT_NAMESPACE,
    MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
    MAX_SIGNATURE_BYTES,
    MAX_SIGNING_KEY_BYTES,
    SIGNATURE_FILENAME,
    _check_path_ancestors,
    _inspect_and_hash_artifact,
    _open_regular_file_nofollow,
    _read_and_validate_allowed_signers,
    _read_regular_file_bytes,
    _scan_dist_directory,
    _validate_signature_armor,
    parse_sha256sums,
    validate_namespace,
    validate_signer_identity,
)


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
        return _release_dist.subprocess.run(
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
        result = _release_dist._run_ssh_keygen(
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

        principals_proc = _release_dist._run_ssh_keygen(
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

        verify_proc = _release_dist._run_ssh_keygen(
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
        existing = _release_dist._read_regular_file_bytes(dest, max_bytes=max(len(data), MAX_MANIFEST_BYTES), label=dest.name)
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
    readback = _release_dist._read_regular_file_bytes(dest, max_bytes=max(len(data), MAX_MANIFEST_BYTES), label=dest.name)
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
        from .aiworkspace import checkout_registry_lock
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
            _release_dist._read_regular_file_bytes(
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
            existing_manifest = _release_dist._read_regular_file_bytes(
                manifest_dest, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME
            )
            existing_sig = _release_dist._read_regular_file_bytes(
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

        check_proc = _release_dist._run_ssh_keygen(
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
        _release_dist._read_regular_file_bytes(manifest_dest, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME)
        if manifest_dest.exists() and not manifest_dest.is_symlink()
        else None
    )
    prev_sig = (
        _release_dist._read_regular_file_bytes(sig_dest, max_bytes=MAX_SIGNATURE_BYTES, label=SIGNATURE_FILENAME)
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

    manifest_bytes = _release_dist._read_regular_file_bytes(manifest_path, max_bytes=MAX_MANIFEST_BYTES, label=MANIFEST_FILENAME)
    sig_bytes = _release_dist._read_regular_file_bytes(sig_path, max_bytes=MAX_SIGNATURE_BYTES, label=SIGNATURE_FILENAME)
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
