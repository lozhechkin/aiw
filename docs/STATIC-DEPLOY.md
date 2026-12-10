# Optional static-site preview and production pipeline

AIWA provides an opt-in, file-verified deployment gate for static sites so a **preview deploy is proven before a production switch**. No live hosting credentials or background jobs are installed by default; build outputs and local staging directories stay outside the synced Google Drive workspace.

## Security and verification invariants

- **No secrets or symlinks in builds:** `deploy-preview` and `deploy-promote` require a regular `index.html` in `--source` and reject any symlink, VCS directory (`.git`, `.hg`, `.svn`), `.env` / `.env.*` file, or key file (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx`).
- **Outside synced storage:** `--source`, `--preview-dir`, and `--prod-dir` must live outside the synced AIWA workspace, must not traverse symlinked ancestor directories, and must not overlap each other. Recorded `targetDir` entries in `DEPLOY.json` are likewise validated as absolute, non-symlinked paths outside the workspace before any local readback.
- **No false URL verification:** A URL plus a local hash alone cannot verify publication. `deploy-preview` and `deploy-promote` refuse URL-only invocations unless `--verify-url` is passed, which fetches every manifest file over HTTPS (without redirects) and verifies its SHA-256 byte-for-byte. When a local target directory is verified alongside a URL without `--verify-url`, `DEPLOY.json` records `"urlVerified": false` and `HANDOFF.md` explicitly lists the remote URL as unverified.
- **Conservative directory replacement:** Local target directories (`--preview-dir` and `--prod-dir`) must be new or empty on first deploy. An existing non-empty directory is only replaced when it is already recorded as that stage's `targetDir` in `DEPLOY.json` and its current contents still match the last recorded `buildDigest`.
- **Preview-before-production gate:** `deploy-promote` refuses to run unless `10 Projects/<slug>/DEPLOY.json` records a verified preview with the **exact same `buildDigest`** (and matching `--commit` if recorded), the current `--source` still matches that digest, and any recorded local `--preview-dir` still matches byte-for-byte.
- **Rollback-safe directory switch, concurrent-edit guard & recovery preservation:** Local switches stage into a sibling directory, verify the digest before renaming, capture the previous directory into a sibling backup, and **re-validate that captured previous tree before committing the switch**. If an operator modified the managed site while staging was in progress, the switch aborts cleanly and restores the edited contents (or preserves the backup recovery path if restoration fails, including across retries). If post-switch verification fails and rollback fails, the recovery copy stays on disk and its exact path is reported in stderr.
- **POSIX serving permissions & platform limits:**
  - **First deploy to a new directory:** keeps restrictive owner-only permissions (`0700` directories / `0600` files) so access is never broadened by default. If a web-server account needs shared read access from the first deploy, pre-create an empty destination with the intended mode (for example `mkdir -m 0755 /path/to/site` or `0750`) before running `deploy-preview` / `deploy-promote`, or `chmod` it once after the initial deploy.
  - **Managed updates on POSIX:** preserve each existing directory and matching file’s supported serving permission bits; new paths inherit their parent’s supported serving bits (stripping special bits and world-writable bits): e.g., `0700` stays `0700`/`0600`, `0750` stays `0750`/`0640`, and `0755` stays `0755`/`0644`, verified after the switch.
  - **Retired backup cleanup:** After successful target readback, cleanup can make owned backup directories writable. If cleanup still fails, stderr identifies the leftover backup and the verified deployment record is saved.
  - **Platform limits:** On POSIX systems that require write permission on a directory when moving it to another parent, a non-writable target root can prevent the switch before publication. POSIX permission preservation applies when `os.name == "posix"`. Extended ACLs, SELinux/AppArmor contexts, ownership (`chown`), and Windows NTFS ACLs remain outside AIWA's scope and are managed by the host operator.

## 1. Stage and verify a preview build

```bash
workspace="$HOME/path/to/synced-drive/AIWorkspace"
build_dir="$HOME/Projects/demo/dist"
preview_dir="$HOME/Deploys/demo-preview"
commit_sha="$(git -C "$HOME/Projects/demo" rev-parse HEAD)"

python3 aiworkspace.py deploy-preview "$workspace" demo \
  --source "$build_dir" \
  --preview-dir "$preview_dir" \
  --commit "$commit_sha" \
  --json
```

To verify a remotely published HTTPS preview instead of (or in addition to) a local directory, pass `--preview-url` together with `--verify-url`:

```bash
python3 aiworkspace.py deploy-preview "$workspace" demo \
  --source "$build_dir" \
  --preview-url "https://preview.example.com/demo" \
  --verify-url \
  --commit "$commit_sha" \
  --json
```

A local production switch requires a verified local preview. The preview directory must remain separate from any recorded production directory. Completed retries preserve later project handoffs. Interrupted handoff delivery resumes only if the prior handoff still matches.

This writes `10 Projects/demo/DEPLOY.json`, updates `10 Projects/demo/HANDOFF.md` with the verified `buildDigest` and proof mode, and prints the JSON receipt. Rerunning the command on an unchanged build is idempotent (`"updated": false`).

### Inspect deployment state and promotion readiness (`deploy-status`)

Use read-only `deploy-status` to inspect a single project's `DEPLOY.json` (defaulting to the active or sole project), optionally verify local target directories (`--check-local`), run a pre-promotion check against `--source`, or render path-free `--shareable` output:

```bash
# Inspect recorded DEPLOY.json without probing local target directories
python3 aiworkspace.py deploy-status "$workspace" demo --json

# Gate promotion in scripts: verify local targets, source digest, and commit SHA
python3 aiworkspace.py deploy-status "$workspace" demo \
  --source "$build_dir" \
  --commit "$commit_sha" \
  --check-local \
  --require-promotion-ready

# Render shareable status without machine-local paths or recorded URLs
python3 aiworkspace.py deploy-status "$workspace" demo --shareable
```

## 2. Promote the verified digest to production

After inspecting the preview, switch production using the exact `buildDigest` from step 1 (`--prod-dir` must be new, empty, or already managed by this project's `DEPLOY.json` at its previous digest):

```bash
prod_dir="$HOME/Deploys/demo-prod"
digest="REPLACE_WITH_64_HEX_BUILD_DIGEST"

python3 aiworkspace.py deploy-promote "$workspace" demo \
  --source "$build_dir" \
  --digest "$digest" \
  --prod-dir "$prod_dir" \
  --commit "$commit_sha" \
  --json
```

For remote HTTPS production verification, pass `--prod-url "https://demo.example.com" --verify-url` so every published file is read back and matched against the verified preview digest.

If `--source` was modified after the preview, if `--preview-dir` drifted, if `--prod-dir` is an unmanaged non-empty directory, or if `--digest` does not match the verified preview in `DEPLOY.json`, `deploy-promote` exits with status `1` and leaves production and `HANDOFF.md` untouched.

## 3. Optional shared CI workflow pattern (opt-in)

When hosting on a shared static platform (such as GitHub Pages, Cloudflare Pages, or an object-storage bucket), keep preview and production as two separate opt-in jobs:

1. **Preview job (pull request or branch push):** Build the static site, deploy to the preview URL, and run `deploy-preview ... --source dist --preview-url <preview-url> --verify-url --commit $GITHUB_SHA --json` to prove every published file matches the local build digest.
2. **Production switch job (manual `workflow_dispatch` with required `digest` input):** Deploy the exact preview artifact to production, then run `deploy-promote ... --source dist --digest "$INPUT_DIGEST" --prod-url <prod-url> --verify-url --commit $GITHUB_SHA` to enforce the preview-digest gate and verify live production readback.

AIWA's own repository does not enable live deployments in `.github/workflows/ci.yml`; adopt this pattern only in projects where the owner has explicitly configured hosting and deployment permissions.
