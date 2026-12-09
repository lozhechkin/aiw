# Opt-in scheduled workspace reports

AIWA does **not** install background jobs during `init` or `setup`. If you want periodic workspace verification reports, run `aiworkspace.py report` manually first and then wire the same command into an existing local scheduler (`cron` on Linux/macOS or `launchd` on macOS).

## Paths and operating contract

| Setting | Recommended location | Why |
| --- | --- | --- |
| **Working directory** | `$HOME/Tools/aiw` (your local clone of AIWA, outside synced folders) | Keeps code and Git metadata out of Google Drive while resolving `aiworkspace.py` and `templates/` predictably |
| **Report output** | `/path/to/synced-drive/AIWorkspace/00 Inbox/status-report-YYYY-MM-DD.md` (`--write-inbox`) | Writes one idempotent file per calendar date in `00 Inbox` (or pass `--output /path/to/report.md` for an external destination) |
| **Error log** | `$HOME/.local/state/aiwa/report.err.log` (outside synced folders) | Captures `AIWorkspace: ...` diagnostics on stderr with exit status `1` when the Drive folder is unmounted, permissions fail, or layout validation fails |
| **GitHub queue (optional)** | Append `--include-github` only when `gh` is authenticated in the scheduler environment | Without `--include-github`, `report` performs zero network calls and notes that remote PR checks were not queried |
| **Scoped milestone rollups (optional)** | Append `--scope "$HOME/.config/aiwa/report-scope.json" --project <slug>` (repeatable) | Restricts the report to explicitly authorized `public`/`personal` projects and adds milestone and dependency cycle rollups (see [multi-host sync and team rollups](MULTI-HOST-SYNC.md)) |

## 1. Test the exact command manually first

Create the local directories for the report command and its error log:

```sh
mkdir -p "$HOME/.local/bin" "$HOME/.local/state/aiwa"
```

Save this script as `$HOME/.local/bin/aiwa-report`. Set the clone, workspace, and Python paths to the ones you use locally. Find the interpreter with `command -v python3` and use its absolute path so the scheduler runs the same version. Keep paths quoted.

```sh
#!/bin/sh
exec 2>>"$HOME/.local/state/aiwa/report.err.log"
aiw_cli_dir="$HOME/Tools/aiw"
workspace='/path/to/synced-drive/AIWorkspace'
python='/usr/bin/python3'
cd "$aiw_cli_dir" || exit 1
exec "$python" aiworkspace.py report "$workspace" --write-inbox >/dev/null
```

Run it manually and check the exit status:

```sh
chmod u+x "$HOME/.local/bin/aiwa-report" &&
  "$HOME/.local/bin/aiwa-report"
```

Check the generated report and confirm the error log is empty:

```bash
workspace='/path/to/synced-drive/AIWorkspace'  # use the same path as the script
ls -l "$workspace/00 Inbox"/status-report-*.md
cat "$HOME/.local/state/aiwa/report.err.log"
```

Re-running the command on the same date when nothing in the workspace changed leaves `status-report-YYYY-MM-DD.md` untouched (same bytes and modification timestamp) and creates no duplicate files. If `$workspace` is unavailable (for example, Google Drive for desktop is quit or unmounted), the command exits with status `1`, writes nothing to `00 Inbox`, and appends an explicit error line (`AIWorkspace: Expected a real directory: ...`) to `$HOME/.local/state/aiwa/report.err.log`.

## 2. Enable in POSIX `cron` (opt-in)

Open your user schedule with `crontab -e`. Add the following single line for 08:30 local time, or update the existing line with the same marker. Save the edited table and inspect it with `crontab -l`.

```cron
30 8 * * * "$HOME/.local/bin/aiwa-report" # aiwa-scheduled-report
```

### How to stop and remove the `cron` schedule

Open `crontab -e` again. Delete only the line ending in `# aiwa-scheduled-report` and save. Use `crontab -l` to verify that the marker is gone and your other entries are present. Reports and the error log stay on disk.

## 3. Alternative: macOS `launchd` user agent (opt-in)

On macOS, if you prefer `launchd` (which also runs after wake when scheduled via `StartCalendarInterval`), save `$HOME/Library/LaunchAgents/local.aiwa.report.plist` with absolute paths (replace `/Users/you/...` with your own paths):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>local.aiwa.report</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/.local/bin/aiwa-report</string>
  </array>
  <key>StandardOutPath</key>
  <string>/dev/null</string>
  <key>StandardErrorPath</key>
  <string>/Users/you/.local/state/aiwa/report.err.log</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>8</integer>
    <key>Minute</key>
    <integer>30</integer>
  </dict>
</dict>
</plist>
```

Load, trigger once manually, and stop/unload when no longer needed:

```bash
mkdir -p "$HOME/.local/state/aiwa"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.aiwa.report.plist"
launchctl kickstart -k "gui/$(id -u)/local.aiwa.report"

# Stop and remove the launchd schedule:
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.aiwa.report.plist" &&
  rm -f "$HOME/Library/LaunchAgents/local.aiwa.report.plist"
```

## Manual verification record (synthetic workspace — no live schedule installed)

Executed the proposed command manually against a disposable synthetic workspace (`setup "$workspace" demo --github https://github.com/example/pilot`) without installing a host schedule:

1. **First run for `2026-12-08`** (`--write-inbox --date 2026-12-08`):
   - Exit status: `0`; `report.err.log` remained empty (`0` bytes).
   - Created `00 Inbox/status-report-2026-12-08.md` (`418` bytes, SHA-256 `f74fccd3655ca889aecc7195dbf75b93207a51116923c9fe3d632e7e16eb7b37`) containing `# Workspace status report (2026-12-08)`, `## Verified`, `## Unverified or blocked`, and `## Projects`.
2. **Repeat run for `2026-12-08`** (after a 1-second delay):
   - Exit status: `0`; `00 Inbox` still contained only `status-report-2026-12-08.md` with identical SHA-256 (`f74fccd3655ca889aecc7195dbf75b93207a51116923c9fe3d632e7e16eb7b37`) and unchanged `mtime` (`writtenFiles[0].updated = false` under `--json`).
3. **Run for a second date (`2026-12-09`)** (`--write-inbox --date 2026-12-09`):
   - Exit status: `0`; `00 Inbox` contained `status-report-2026-12-08.md` and `status-report-2026-12-09.md` (`# Workspace status report (2026-12-09)`), with the `2026-12-08` file unchanged.
4. **Failure check on an unavailable workspace** (`.../unmounted-drive/AIWorkspace`):
   - Exit status: `1`.
   - `report.err.log` recorded: `AIWorkspace: Expected a real directory: .../unmounted-drive/AIWorkspace`.
