# Multi-host sync discovery and scoped team rollups

AIWA keeps shared project documents (`AGENTS.md`, `00 Inbox/`, `10 Projects/`, `20 Library/`, `30 Templates/`, `90 Archive/`, and `99 System/`) portable across machines and sync providers while isolating machine-local Git checkouts and state outside the synced folder.

## 1. Optional non-Drive workspace discovery

In addition to Google Drive for desktop (`discover-drive`), `discover-sync` and `doctor --sync-search-root` inspect an explicitly chosen parent directory for Google Drive, iCloud Drive, OneDrive, Dropbox, and Syncthing folders without scanning host-wide defaults or writing files. Returned paths are always relative to `--search-root` (or `--sync-search-root`).

```bash
sync_parent="/path/to/sync-root"

# Inspect all supported sync providers under an explicit parent directory
python3 aiworkspace.py discover-sync --search-root "$sync_parent"

# Filter to specific sync backends in read-only setup diagnostics
python3 aiworkspace.py doctor \
  --sync-search-root "$sync_parent" \
  --sync-provider syncthing \
  --sync-provider dropbox \
  --require-git \
  --hints
```

Keep Git repositories and `AIWORKSPACE_STATE_HOME` (or `~/.config/aiwa/checkouts.json`) outside all synced directories on every host:

- **Host A** (for example, Google Drive at `/path/on/host-a/My Drive/AIWorkspace`) clones `demo` to `/path/on/host-a/Projects/demo` and records that checkout in Host A's local `checkouts.json`.
- **Host B** (for example, Syncthing at `/path/on/host-b/Syncthing-Work/AIWorkspace`) syncs the shared workspace files, runs `check` and `summary` (seeing `checkout.status = "unregistered"` before cloning locally), clones `demo` to `/path/on/host-b/Repos/demo`, and satisfies the same `check` and `summary` contracts without modifying shared workspace files or leaking either host's local paths.
- For multi-host static-site deployments, verify published HTTPS URLs (`deploy-preview --preview-url https://... --verify-url` and `preview-verify`) rather than relying on host-specific `--preview-dir` paths.

## 2. Scoped milestone and dependency rollups in `report`

To generate a cross-project report with milestone progress, upstream blockers, and dependency cycle checks across authorized projects only, supply an operator-maintained scope JSON file outside project/inbox folders together with explicit `--project` flags:

```bash
scope_file="$HOME/.config/aiwa/report-scope.json"
workspace="/path/to/synced-drive/AIWorkspace"

cat > "$scope_file" <<'EOF'
{
  "core": "public",
  "web-app": "personal"
}
EOF

python3 aiworkspace.py report "$workspace" \
  --scope "$scope_file" \
  --project core \
  --project web-app \
  --date 2026-12-09 \
  --write-inbox
```

Scoped reporting enforces the same boundary rules as `milestones`:

- `--project` and `--scope` must be passed together (`--milestone <name>` optionally filters to one milestone within that selection).
- Only `public` and `personal` projects listed in `--scope` are accepted; unlisted or `confidential` projects and conflicting `PROJECT.md` `sensitivity:` frontmatter fail before any output file is written.
- Dependencies targeting projects outside the selected `--project` set are reported anonymously as `outside selected scope`, and `activeProject` is omitted when `99 System/ACTIVE_PROJECT` points outside the selected set.
