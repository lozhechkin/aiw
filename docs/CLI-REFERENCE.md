# CLI Reference

`aiworkspace.py` (or the installed `aiwa` console script) is a pure Python 3.9+ standard-library CLI. Run `python3 aiworkspace.py <command> --help` (or `aiwa <command> --help`) for exact flags and defaults.

The mode column describes the default side effects and any flags that enable writes.

## Start Here — 5 Core Daily Commands

New to AIWA? Ignore the rest of this reference until you need it — these five commands cover 90% of everyday cross-model work:

- `aiwa demo` — try the full Model A → `HANDOFF.md` → Model B loop offline in 10 seconds (zero setup).
- `aiwa setup <root> <slug>` — initialize a workspace and create or reuse a project.
- `aiwa status <root>` — see a concise read-only overview (health check, active project, tasks, notes, latest handoff).
- `aiwa start <root> [slug]` — load verified state before starting a chat in any model.
- `aiwa close <root> [slug] --result ... --evidence ... --next-action ...` — archive and save a verified handoff checkpoint.

Everything below is optional operational, sync, deploy, skills, or evaluation tooling.

## Bootstrap, Layout, and Diagnostics

See [QUICKSTART.md](QUICKSTART.md), [ONBOARDING.md](ONBOARDING.md), [MULTI-HOST-SYNC.md](MULTI-HOST-SYNC.md), and [ARCHITECTURE.md](ARCHITECTURE.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `init` | Writes workspace | Initialize a new or empty AIWA workspace folder |
| `demo` | Ephemeral temp dir (or `--keep DIR`) | Run a zero-setup 10-second offline walkthrough (`--scenario quick` or `--scenario billing` with a real 3-test bug-fix handoff) |
| `setup` | Writes workspace | Initialize a workspace and create or reuse one project in a single guided step (`--goal`, `--constraint`, `--allow-in-git`) |
| `adopt` | Read-only with `--dry-run`; otherwise writes external workspace | Non-destructively adopt an existing Git repo into an external workspace: detects Git origin, `README.md` goal, `TODO.md` tasks, and preserves repo-local `AGENTS.md` / `CLAUDE.md` untouched |
| `new` | Writes workspace | Create a project under `10 Projects/<slug>/` without replacing existing files |
| `check` | Read-only | Validate workspace layout, project metadata, and active-project pointers |
| `status` | Read-only | Show a concise workspace overview (version, check state, active project, project and inbox note counts, task totals, and latest handoff) with optional `--json` |
| `doctor` | Read-only | Check workspace layout, checkout and deployment state, Git availability, and optional Drive/multi-provider sync discovery (`--sync-search-root`) or GitHub remote access. Use `--hints` for suggested repairs or `--json` for the structured diagnostic report |
| `discover-drive` | Read-only | Discover local Google Drive for desktop mount paths |
| `discover-sync` | Read-only | Inspect only the supplied `--search-root` and return relative sync folder locations |
| `select` | Writes workspace | Record the default active project in `99 System/ACTIVE_PROJECT` |
| `upgrade` | Writes workspace or previews with `--dry-run` | Upgrade an existing workspace layout without overwriting user project files; reports duplicate `TASKS.md` rows and optionally deduplicates via `--dedupe-tasks` |

## Git Checkouts

See [ARCHITECTURE.md](ARCHITECTURE.md) and [INTEGRATIONS.md](INTEGRATIONS.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `clone` | Writes local checkout and machine-local registry | Clone a project's linked GitHub repository outside the synced workspace and record its local path |
| `checkout-path` | Read-only | Print and verify the machine-local Git checkout path for a project |
| `checkout-rebind` | Read-only with `--dry-run`; otherwise updates local checkout registry and `project.json` | Safely rebind a moved project Git checkout after checking Git root-commit identity (`--force` required to switch to a different repository) |

## Daily Session, Notes, and Handoffs

See [RESUMPTION-REHEARSAL.md](RESUMPTION-REHEARSAL.md) and [SCHEDULED-REPORTS.md](SCHEDULED-REPORTS.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `start` | Read-only | Read the selected or active project's brief, tasks, and latest handoff |
| `note` | Writes workspace | Create a readback-verified dated note in `00 Inbox` without overwriting |
| `note-list` | Read-only | List dated Markdown notes in `00 Inbox` with optional `--project`, `--limit`, and `--json` |
| `handoff` | Writes workspace | Archive prior meaningful `HANDOFF.md` and record a verified work handoff |
| `handoff-log` | Read-only | Inspect and filter a project's latest and archived handoffs (`--since`, `--until`, `--query`, `--blockers-only`, `--include-snapshots`, `--limit`, `--shareable`) |
| `close` | Writes workspace (runs `--verify-cmd` if passed) | Run verified `aiwa-close`: update `TASKS.md`, optionally run `--verify-cmd` (exit code + SHA-256), optionally persist `--decision` to `PROJECT.md` via `--persist-decision`, archive and write `HANDOFF.md`, and run `check` |
| `project-archive` | Writes workspace and local checkout registry | Move one project into a dated archive, verify its contents and clear its active and checkout pointers. Use `--dry-run` to preview. |
| `project-restore` | Read-only with `--list` or `--dry-run`; otherwise writes workspace (and local checkout registry with `--checkout`) | List verified archived project snapshots in `90 Archive/<slug>/` or restore one into `10 Projects/<slug>/` without overwriting active work |
| `archive-handoff` | Writes workspace | Copy a verified project `HANDOFF.md` into `90 Archive/<slug>/` |
| `summary` | Read-only | Summarize tasks, handoffs, and local checkouts across projects |
| `milestones` | Read-only | Summarize selected `--project` entries using `--scope`; dependencies outside the selection appear anonymously |
| `report` | Prints by default | Generate a cross-project report (optionally scoped with `--project`, `--scope`, and `--milestone` for dependency and milestone rollups). Save with `--write-inbox` or `--output` |

## Task Management

See [QUICKSTART.md](QUICKSTART.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `task-list` | Read-only | List and filter task rows in a project's `TASKS.md` (`--status`, `--open-only`, `--owner`, `--query`, `--shareable`) |
| `task-add` | Writes workspace | Idempotently add a task row to the selected or active project's `TASKS.md` |
| `task-update` | Writes workspace | Update an existing task row in the selected or active project's `TASKS.md` |

## Status Cards and Phone Index

See [STATUS-CARDS.md](STATUS-CARDS.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `status-card` | Read-only / optional output file | Render a phone-friendly shareable status card for one project without local paths |
| `status-index` | Read-only / optional output file | Render a one-page index of explicitly selected project status cards |

## Voice Handoffs

See [VOICE-HANDOFF.md](VOICE-HANDOFF.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `voice-handoff` | Writes workspace | Idempotently record a voice-to-text handoff into `TASKS.md` and `HANDOFF.md` |
| `voice-lookup` | Read-only | Look up and verify a recorded voice handoff by durable session ID across active projects and `90 Archive` |

## GitHub PRs and Inter-Assistant Handoff Inbox

See [INTEGRATIONS.md](INTEGRATIONS.md) and [RECEIVER-RESTART-ACCEPTANCE.md](RECEIVER-RESTART-ACCEPTANCE.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `pr-status` | Read-only | Report a GitHub PR head SHA and its CI check results |
| `pr-queue` | Read-only | Report open PR heads across linked or specified GitHub repositories |
| `review-handoff` | Writes workspace | Record verified GitHub PR evidence into a project's `HANDOFF.md` |
| `inbox-check` | Read-only | Discover inter-assistant handoff PRs and ACK/RESULT receipts |
| `inbox-lookup` | Read-only | Look up one inter-assistant handoff PR at an exact request head SHA |
| `inbox-ack` | Writes GitHub comment or previews with `--dry-run` | Acknowledge an exact handoff revision and verify the receipt |
| `inbox-result` | Writes GitHub comment or previews with `--dry-run` | Record and verify the result commit on the handoff PR |
| `inbox-config` | Read-only or writes `project.json` | Inspect, preview, or update per-project inbox settings in `project.json` |

## Google Docs (Optional)

See [INTEGRATIONS.md](INTEGRATIONS.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `docs-read` | Read-only | Read a Google Doc and report its current revision ID |
| `docs-append` | Writes remote Doc | Append `stdin` to a Google Doc with a revision guard |

## Static-Site Deploy Gate (Optional)

See [STATIC-DEPLOY.md](STATIC-DEPLOY.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `deploy-preview` | Writes local evidence and optional preview directory | Verify a build and record preview evidence. Use `--verify-url` to read back an already published preview |
| `deploy-promote` | Writes local evidence and optional production directory | Require matching preview proof, then stage locally or read back an already published site with `--verify-url` |
| `deploy-status` | Read-only | Inspect recorded `DEPLOY.json` state, optional `--check-local` target parity, `--shareable` path/URL redaction, and `--source` promotion preflight (`--require-promotion-ready`) |
| `preview-verify` | Read-only | Verify the selected project’s previously verified preview against `--build-dir` and its recorded digest. Requires `--project` and `--scope` |

## Portable Skills Distribution

See [SKILLS-BUNDLE.md](SKILLS-BUNDLE.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `skills-bundle` | Writes bundle output | Build a deterministic portable skills bundle with a SHA-256 manifest |
| `skills-install` | Preview or writes target dir | Install or update a verified portable skills bundle locally with conflict preservation |
| `skills-verify` | Read-only | Verify a portable skills bundle (`--bundle`) or audit local installation drift (`--installed`, optionally compared against `--bundle`) |
| `skills-mirror` | Prints by default | Render a verified skills bundle as Markdown. Save to a file with `--output` |

## Signed Release Distribution

See [RELEASE-DISTRIBUTION.md](RELEASE-DISTRIBUTION.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `release-manifest` | Writes `SHA256SUMS` and optional `SHA256SUMS.ssig` | Validate release archives, write deterministic `SHA256SUMS`, and optionally sign with OpenSSH (`ssh-keygen -Y`) |
| `release-verify` | Read-only | Verify a release directory's detached OpenSSH signature, exact artifact inventory, SHA-256 digests, and wheel `RECORD` integrity |

## Multi-Provider Meta-Eval

See [EVAL.md](EVAL.md).

| Command | Mode | Purpose |
| --- | --- | --- |
| `eval` | Read-only (`prod`, `drift`, `recommend-router`, `report`) or writes local `0600` `eval.db` (`run`) | Run local-first multi-provider evaluation (`prod`, `run`, `drift`, `recommend-router`, `report`) with `surplus-only` FinOps budget guard, confidential local-only isolation, and rolling model drift alerts |

For `milestones`, `preview-verify`, and scoped `report`, supply an existing local classification file with `--scope FILE` kept outside `00 Inbox`, `10 Projects`, `20 Library`, `30 Templates`, `90 Archive`, and `99 System`. Its JSON object maps each authorized project slug to a verified class, for example `{"demo":"public"}`. The operator selects authorized projects explicitly. The commands accept public and personal entries, reject conflicting passport labels, and skip unselected projects. Keep this file outside untrusted project edits.

Preview verification additionally requires an exact HTTPS `previewUrl` in the selected project’s operator-provided entry, for example `{"demo":{"sensitivity":"public","previewUrl":"https://preview.invalid/demo"}}`. A class-only entry authorizes local reporting only. The verifier compares the approved address with the stored preview stage before fetching any files.
