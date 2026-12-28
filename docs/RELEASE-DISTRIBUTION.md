# Signed release distribution and offline verification

AIWA supports deterministic SHA-256 release manifests (`SHA256SUMS`) and detached OpenSSH cryptographic signatures (`SHA256SUMS.ssig`) using only the Python standard library and OpenSSH 8.2+ (`ssh-keygen -Y`).

## Security and verification invariants

- **Detached cryptographic proof required for verification:** `release-verify` never accepts hashes alone. It verifies `SHA256SUMS.ssig` over the exact in-memory bytes of `SHA256SUMS` against an explicit `--allowed-signers` file and `--signer-identity` within the `aiwa-release-v1` signature namespace before trusting any checksum entry.
- **Pinned signer principals only:** Wildcard or negated principals (`*`, `?`, `!`), `cert-authority` options, and OpenSSH certificate key types (`*-cert-v01@openssh.com`) in `allowed_signers` are rejected so verification always binds to an explicit pinned public key and identity (for example `release@example.invalid`).
- **Trust anchors and keys stay outside `dist/`:** Both `--signing-key` and `--allowed-signers` must live outside the release directory (`dist_dir`), symlinks anywhere along the selected paths or inside `dist_dir` are rejected, and `ssh-keygen` runs non-interactively with ambient `SSH_AUTH_SOCK`/`SSH_ASKPASS` cleared (public keys and agent fallback are rejected).
- **Exact directory inventory (no unsigned drop-in artifacts):** `release-verify` inspects the entire distribution directory and fails if any unlisted `.whl`, `.tar.gz`, `.tgz`, `.zip`, extra file, subdirectory, or symlink is present alongside the signed artifacts. This prevents an unsigned wheel in the same folder from being selected by `pip install --find-links`.
- **Internal archive and wheel `RECORD` checks:** Both `release-manifest` and `release-verify` inspect every archive on a pinned open file descriptor before accepting it—rejecting path traversal (`..`, leading `/`), archive symlinks/devices, PEP 427 wheel filename/version mismatches against `.dist-info`, and any `.whl` whose `.dist-info/RECORD` digests or member list do not match the archive contents byte-for-byte.

## 0. Pre-Release Scope Audit (before tagging `vX.Y.Z`)

Before cutting a public tag or publishing GitHub Release notes, run a mandatory scope audit over everything added since the previous release tag:

```bash
git diff --stat <prev-tag>..main
```

Review every new module, CLI subcommand, and directory under `modules/*/examples/` against the **5-second Product Scope test** (see [`CONTRIBUTING.md`](../CONTRIBUTING.md)):
1. **Product fit:** If an external developer opens this file on GitHub, is it immediately clear within 5 seconds why it belongs in an AI Workspace toolkit?
2. **Non-Goals check:** Remove any off-topic showcase apps, games, lifestyle widgets, or duplicate examples **before** creating the tag.
3. **CI & hygiene:** Confirm `python3 -m unittest discover -s tests` (including `tests/test_public_hygiene.py`) and `gitleaks` pass with zero findings.

## 1. Build and sign a release directory (`release-manifest`)

Signing requires a POSIX host with inherited file descriptors available through `/dev/fd` or `/proc/self/fd`. The signer opens the same file that AIWA validated. It makes no named temporary copy of the private key. On hosts without that mechanism use a supported host to sign; unsigned manifest generation and signature verification remain available.

Manifest producers using this command take an exclusive OS lock for the distribution directory during generation and rollback. On Windows the lock file lives next to the directory. If a producer stops between replacing the two files, rerun generation with the intended signer and verify the pair before distribution.

Keep the signing key and `allowed_signers` file outside the distribution directory:

```bash
dist_dir="/path/to/release/dist"
signing_key="/path/to/keys/aiwa_release_ed25519"
allowed_signers="/path/to/trust/allowed_signers"

# Example allowed_signers entry (pinning both principal and namespace):
# release@example.invalid namespaces="aiwa-release-v1" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA...

python3 aiworkspace.py release-manifest "$dist_dir" \
  --signing-key "$signing_key" \
  --signer-identity "release@example.invalid" \
  --allowed-signers "$allowed_signers" \
  --json
```

This validates every `.whl`, `.tar.gz`, `.tgz`, and `.zip` in `$dist_dir`, writes canonical `SHA256SUMS` (`<sha256>  <filename>`), generates `SHA256SUMS.ssig` in the `aiwa-release-v1` namespace, and verifies the resulting directory against `$allowed_signers`. Rerunning on unchanged artifacts with a valid signature is idempotent (`"updated": false`).

## 2. Verify a downloaded release before installing (`release-verify`)

On a target machine, verify the downloaded release folder against your pinned `allowed_signers` file before installing from `$dist_dir`:

```bash
python3 aiworkspace.py release-verify "$dist_dir" \
  --allowed-signers "$allowed_signers" \
  --signer-identity "release@example.invalid" \
  --json

# Standard sha256sum / shasum tools also understand SHA256SUMS directly:
(cd "$dist_dir" && sha256sum -c SHA256SUMS)

# Install offline from the verified directory only after release-verify exits 0:
python3 -m pip install --no-index --find-links "$dist_dir" aiwa
```

If `SHA256SUMS` or `SHA256SUMS.ssig` is missing or modified, if the signing key or namespace differs, if an artifact byte changes, or if an unlisted file is placed in `$dist_dir`, `release-verify` exits with status `1`.
