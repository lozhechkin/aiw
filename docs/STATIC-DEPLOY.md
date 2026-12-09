# Optional static-site preview and production pipeline

AIWA provides an opt-in, file-verified deployment gate for static sites so a **preview deploy is proven before a production switch**. No live hosting credentials or background jobs are installed by default; build outputs and local staging directories stay outside the synced Google Drive workspace.

## Security and verification invariants

- **No secrets or symlinks in builds:** `deploy-preview` and `deploy-promote` require a regular `index.html` in `--source` and reject any symlink, VCS directory (`.git`, `.hg`, `.svn`), `.env` / `.env.*` file, or key file (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx`).
- **Outside synced storage:** `--source`, `--preview-dir`, and `--prod-dir` must live outside the synced AIWA workspace and must not overlap each other.
- **Deterministic content digest:** Every file under `--source` is hashed with SHA-256 in sorted path order to compute one `buildDigest`.
- **Preview-before-production gate:** `deploy-promote` refuses to run unless `10 Projects/<slug>/DEPLOY.json` records a verified preview with the **exact same `buildDigest`** (and matching `--commit` if recorded), the current `--source` still matches that digest, and any recorded local `--preview-dir` still matches byte-for-byte.
- **Rollback-safe directory switch & handoff preservation:** Local switches stage into a sibling directory, verify the digest before renaming, restore the previous directory if verification fails, and archive any prior meaningful `HANDOFF.md` into `90 Archive/<slug>/`.

## 1. Stage and verify a preview build

```bash
workspace="$HOME/path/to/synced-drive/AIWorkspace"
build_dir="$HOME/Projects/demo/dist"
preview_dir="$HOME/Deploys/demo-preview"
commit_sha="$(git -C "$HOME/Projects/demo" rev-parse HEAD)"

python3 aiworkspace.py deploy-preview "$workspace" demo \
  --source "$build_dir" \
  --preview-dir "$preview_dir" \
  --preview-url "https://preview.example.com/demo" \
  --commit "$commit_sha" \
  --json
```

This writes `10 Projects/demo/DEPLOY.json`, updates `10 Projects/demo/HANDOFF.md` with the verified `buildDigest` and preview location, and prints the JSON receipt. Rerunning the command on an unchanged build is idempotent (`"updated": false`).

## 2. Promote the verified digest to production

After inspecting the preview, switch production using the exact `buildDigest` from step 1:

```bash
prod_dir="$HOME/Deploys/demo-prod"
digest="REPLACE_WITH_64_HEX_BUILD_DIGEST"

python3 aiworkspace.py deploy-promote "$workspace" demo \
  --source "$build_dir" \
  --digest "$digest" \
  --prod-dir "$prod_dir" \
  --prod-url "https://demo.example.com" \
  --commit "$commit_sha" \
  --json
```

If `--source` was modified after the preview, if `--preview-dir` drifted, or if `--digest` does not match the verified preview in `DEPLOY.json`, `deploy-promote` exits with status `1` and leaves production and `HANDOFF.md` untouched.

## 3. Optional shared CI workflow pattern (opt-in)

When hosting on a shared static platform (such as GitHub Pages, Cloudflare Pages, or an rsync/object-storage bucket), keep preview and production as two separate opt-in jobs:

1. **Preview job (pull request or branch push):** Build the static site, upload/deploy to the preview environment, verify HTTP readback, and run `deploy-preview ... --source dist --preview-url <preview-url> --commit $GITHUB_SHA --json` to record the verified `buildDigest`.
2. **Production switch job (manual `workflow_dispatch` with required `digest` input):** Rebuild or download the exact preview artifact, run `deploy-promote ... --source dist --digest "$INPUT_DIGEST" --prod-url <prod-url> --commit $GITHUB_SHA` to enforce the preview-digest gate, and only then publish the verified artifact to production.

AIWA's own repository does not enable live deployments in `.github/workflows/ci.yml`; adopt this pattern only in projects where the owner has explicitly configured hosting and deployment permissions.
