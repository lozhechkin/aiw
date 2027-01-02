# Changelog

## Unreleased

## 1.5.7 (2027-01-02)

Pre-Show-HN reliability & first-run polish release addressing all findings from the `1.5.6` external audit (`from152.py`, `during.py`, `move.py`) and `T-9627`:

- **TOCTOU guard during `--verify-cmd` (`during.py`, P0/P1):** captures Git `HEAD` and tracked working-tree fingerprint before and after running `--verify-cmd`; if source files or `HEAD` change while tests run, marks verification `verification_invalidated` (blocks `--strict-evidence`, prevents auto-`Done`, and records `[failed: cmd exit=invalidated ...]`).
- **Legacy `1.5.2` → `1.5.7` identity migration (`from152.py`, P0):** `aiwa upgrade` detects valid linked Git checkouts missing `repoRootCommits`, verifies continuity against recorded commits (`lastCloseCheckoutFingerprint` / `HANDOFF.md` `head=`), and migrates `repoRootCommits`, `repoIsShallow`, and `repoAnchorCommit`; unmigrated checkouts report `identity_unverified` instead of `verified`, and mismatches fail closed even before running `upgrade`.
- **Shallow clone & `git fetch --unshallow` continuity (`move.py`, P1):** `check_checkout_identity` and `checkout-rebind` recognize deepened shallow clones (`compatible_deepened`) and full-to-shallow rebinds sharing a verified commit (`compatible_shallow`) without false `identity_mismatch`.
- **Unavailable checkout visibility across `start`, `status-card`, and `status-index` (`move.py`, P1):** moved/missing checkouts set `staleness.stale=true`, `codeState="checkout_unavailable"`, `currentVerification="unknown"`, and render explicit `Current checkout: Unavailable — reconnect with checkout-rebind and re-verify.` notices.
- **`T-9627` edge-case hardening:** `clone_project` validates `check_checkout_identity` before overwriting bindings/`repoRootCommits`; `close --task` falls back to case-insensitive matching to prevent duplicate conflicting rows; `adopt --replace-tasks` with an empty `TODO.md` backs up and writes a clean empty task table matching its JSON report.
- **Show-HN-ready `README.md`:** runnable-from-empty-dir one-liner featuring `demo --scenario billing`, real output excerpt, `adopt` quickstart, "Why not just `AGENTS.md` + Git?", and explicit verification boundaries up front.

## 1.5.6 (2027-01-02)

Hardening release closing all 3 bugs caught autonomously by Execution Breaker Round 3 (`aiwa-blind-audit break-cli` v2.2 with Scenario 7):

- **Persist `repoRootCommits` in `setup --github` & `clone` (P0):** `clone_project` and `setup_workspace` now record Git root commit SHAs in `project.json` and check identity on reuse, so replacing a cloned checkout with an unrelated Git repository carrying the exact same `origin` URL fails closed across `setup`, `start`, and `close --strict-evidence --verify-cmd`.
- **Block unborn/non-git repos on re-`adopt` (P0):** `_check_existing_project_identity` now delegates directly to `check_checkout_identity`, rejecting unborn (`git init`, 0 commits) or non-git directories at the old checkout path instead of importing foreign tasks.
- **Enforce & recover missing `TASKS.md` table separator (P1):** `_validate_workspace` (`aiwa check`) now checks `has_valid_task_table` in addition to `find_malformed_task_rows`, and `aiwa upgrade` deterministically restores a missing Markdown delimiter row with an archive backup.

## 1.5.5 (2027-01-02)

Core identity, relocation, and verification-trust release addressing all P0/P1 findings from the 1.5.2 external audit:

- **Fail-closed verification when linked checkout disappears (P0-1):** `aiwa close --verify-cmd` and `--strict-evidence` refuse to silently fall back to `cwd=workspace` when a project's bound checkout is missing or invalid (`verificationRoot` recorded explicitly).
- **Git repository identity guard (`repoRootCommits`, P0-2):** `aiwa adopt` records root commit SHAs in `project.json`; replacing a checkout at the same directory path with an unrelated Git repository triggers `checkout.status="identity_mismatch"`, `staleness.stale=true`, blocks `adopt`, and blocks `--verify-cmd`.
- **Safe checkout relocation (`aiwa checkout-rebind`, P1-1):** explicit `aiwa checkout-rebind <ws> <slug> <new_checkout> [--dry-run] [--force]` verifies Git history compatibility and updates the machine-local binding without touching tasks, decisions, or handoffs.
- **Unified code staleness across `status-card` & `status-index` (P1-2):** `status-card` and `status-index` now report `staleness` / `codeState` alongside handoff age (`freshness`), flagging `Current checkout: Changed after verification — reverification required` whenever code changed after verification.
- **Legacy duplicate-task detection & `--dedupe-tasks` (P1-3):** `aiwa upgrade` reports `duplicateTasks` (including `Open` + `Done` conflicts left after splitting v1.5.0 glued rows) and supports opt-in `--dedupe-tasks` with `--dry-run` preview and archive backup.
- **Real-bug 3-test demo (`aiwa demo --scenario billing`):** self-contained offline walkthrough creating a local Git repo with a real bug (`119 USD != 20 USD`), 3 `unittest` tests, `adopt`, failing run, `ARCH-02` handoff, fresh `start`, 4-line fix, and strict `3/3` verification.
- **Symlink-safe concurrent test (`tests/test_v151_retest_regressions.py`):** resolves canonical temp dir (`Path(tempfile.gettempdir()).resolve()`) and asserts `handoff-log` exit code `0`.

## 1.5.4 (2027-01-02)

Hardening release fixing all 6 edge-case bugs caught autonomously by Round 2 of our Layer 2 Adversarial Execution Breaker (`aiwa-blind-audit break-cli`):

- **Preserve user-edited `Example` rows on re-`adopt` (P0):** `is_placeholder_task_row` now checks all 5 columns (including the untouched template `Blocker or next action`), so editing column 5 of the starter row is never treated as a removable placeholder.
- **No lossy 140-char truncation on `TODO.md` task import (P1):** `_extract_todo_tasks` keeps full normalized single-line task titles so long tasks sharing a common prefix never collide.
- **Honest `--replace-tasks --dry-run` plan (P1):** dry-run now lists replaced items in `tasksReplaced` and leaves `tasksSkippedExisting` empty when `--replace-tasks` is set.
- **Non-Git folder slug-collision protection (P1):** `aiwa adopt` persists `adoptedLocalRepo` for non-Git directories too, blocking two distinct folders sharing the same basename (`one/app` vs `two/app`).
- **Regex-anchored evidence verification parsing (P1):** `_extract_evidence_flags` matches only structured CLI suffix tags (`[failed: cmd exit=...]`, `[verified: cmd exit=0...]`), preventing literal filenames like `[failed: cmd].txt` from spoofing verification status.
- **Detect task rows missing leading `|` (P1):** `find_malformed_task_rows` flags broken pipe-delimited rows lacking a leading `|` directly attached to the task table so `aiwa check` never silently hides subsequent rows.

## 1.5.3 (2027-01-02)

Hardening release fixing all 5 issues caught autonomously by our new Layer 2 Adversarial Execution Breaker (`aiwa-blind-audit break-cli`):

- **Preserve custom sections/notes in `TASKS.md` during re-`adopt` (P0):** `aiwa adopt` (without `--replace-tasks`) now inserts new `TODO.md` rows directly into the existing table (removing only the template `Example` placeholder row) instead of rewriting the whole file, preserving all custom user headings and notes; `--replace-tasks` always backs up any non-empty `TASKS.md` to `90 Archive/`.
- **Strict detection of pipe-omitted task rows (P0):** `find_malformed_task_rows` now flags broken task table lines attached to a task table (including rows missing a trailing `|`), so `aiwa check` fails closed and `aiwa adopt` refuses to overwrite malformed `TASKS.md` silently.
- **Untracked nested directory staleness detection (P1):** `compute_checkout_dirty_fingerprint` uses `git status --porcelain=v1 -z --untracked-files=all` and hashes untracked file contents (up to 256 KB), catching post-close edits inside brand-new untracked subdirectories (`src/new.py`).
- **Honest JSON separation of verified vs reported results (P1):** `parse_handoff_text`, `start --json`, `summary --json`, and `status-card --json` keep `Last verified result` / `lastVerifiedResult` empty/`null` whenever verification failed or was unverified, while preserving the text under `Last reported result` / `lastReportedResult`.
- **No automatic `verified=true` on `- Last reported result:` handoffs (P1):** `summarize_handoff_verification` returns `verified=false` and `status-card` renders `Last reported result (unverified)` when a handoff uses `- Last reported result:` without a mechanical `[checked:]` / `[verified: cmd exit=0]` tag.

## 1.5.2 (2027-01-02)

- **Safe merge-preserving re-`adopt` (P0-1):** re-running `aiwa adopt` on an already-adopted repository now preserves all existing `TASKS.md` statuses (including `Done`) and workspace-only tasks by default, appends only new `TODO.md` items, and reports `existingTasksPreserved`, `tasksToAdd`, `tasksSkippedExisting`, and `statusConflicts` in both `--dry-run` and apply. Added explicit `--replace-tasks` (which backs up prior `TASKS.md` into `90 Archive/<slug>/TASKS-<date>.md` first).
- **Project identity / checkout collision guard (P0-2):** `aiwa adopt` (including `--dry-run`) refuses to mix two different repositories sharing the same folder name (e.g. `one/ledger` vs `two/ledger`), failing closed with a suggested distinct `--slug` and persisting a stable `projectId` in `project.json`.
- **Revert-to-clean staleness detection (P1-1):** `aiwa start` compares the current checkout fingerprint unconditionally against `lastCloseCheckoutFingerprint`, detecting when a previously verified uncommitted fix is reverted to clean `HEAD` (`git restore` / file revert) or when `HEAD` changes.
- **Unified verification state & no silent `Done` on failed `--verify-cmd` (P1-2):** added structured `verification` (`status`, `verified`, `evidenceStatus`, `commandStatus`) to `start --json`, `summary --json`, and `status-card`; `status-card` Markdown explicitly flags `Last reported result (verification FAILED)` + Evidence; `aiwa close --task` with a failing `--verify-cmd` (when `--task-status` is omitted) defaults to `In Review` instead of silently marking the task `Done`.
- **Automatic recovery of legacy v1.5.0 glued `TASKS.md` rows (P1-3):** `aiwa upgrade` (with `--dry-run` preview and backup into `90 Archive/<slug>/TASKS-<date>.md`) deterministically splits v1.5.0 glued `||` task rows when unambiguous and validates the repaired workspace.

## 1.5.1 (2027-01-02)

- **Multi-task `aiwa adopt` fix & `aiwa check` table validation (P0):** fixed missing newline between imported `TASKS.md` rows in `aiwa adopt`, added mandatory round-trip `parse_tasks_text` verification after import, and upgraded `aiwa check` (`_validate_workspace`) to reject malformed task table rows (`len(cells) != 5`).
- **Per-project write lock for concurrent sessions (P0):** added cross-platform advisory `project_write_lock` (`fcntl.flock` / `msvcrt.locking`, stored outside the synced workspace) around `close`, `handoff`, `task-add`, `task-update`, and `adopt` so concurrent `aiwa close` processes serialize cleanly with zero silent task or handoff loss.
- **Local-only Git checkout linking without GitHub origin (P1):** `aiwa adopt` and `lookup_checkout` now link local-only Git repositories (via both checkout registry and `project.json` `adoptedLocalRepo`), enabling `verify_evidence`, `--verify-cmd`, and `aiwa start` without any GitHub remote.
- **Independent evidence & command verification + honest result label (P1):** under `--strict-evidence`, BOTH evidence verification and `--verify-cmd` (when provided) must pass; `HANDOFF.md` displays file/commit evidence status and command verification status independently (`[unverified: ...] | [verified: cmd exit=0 ...]`); unverified/failed closes write `- Last reported result:` instead of `- Last verified result:` (parsed backwards-compatibly).
- **Accurate staleness detection (P1):** `aiwa start` ignores cache artifacts (`__pycache__/`, `*.pyc`, `.pytest_cache/`) inside `10 Projects/<slug>/` and saves the checkout working-tree fingerprint at `aiwa close` time (`lastCloseCheckoutFingerprint` in `project.json`) so pre-existing uncommitted changes no longer trigger false warnings while post-close edits still warn immediately.

## 1.5.0 (2027-01-02)

- **Non-destructive existing-repo adoption (`aiwa adopt`):** `aiwa adopt <repo> [--workspace DIR] [--slug SLUG] [--dry-run] [--json]` detects Git origin, `README.md` goal, `TODO.md` tasks, and repo-local `AGENTS.md` / `CLAUDE.md`, creates an external workspace, imports tasks cleanly without placeholder `Example` rows, links the checkout, and leaves the code repo working tree 100% untouched.
- **Executable evidence verification (`aiwa close --verify-cmd`):** runs an opt-in verification command inside the linked checkout (or workspace root), records exit code, Git HEAD, and stdout/stderr SHA-256 digest in `HANDOFF.md` (`[verified: cmd exit=0 ... sha256=...]`) and `commandVerification` JSON, and rejects closing under `--strict-evidence` when the command exits non-zero.

## 1.4.1 (2027-01-02)

- **Positional `aiwa doctor <workspace>`:** `doctor` now accepts either a positional workspace path or `--root <workspace>` for consistency with `status`, `check`, `start`, and `close`.
- **`aiwa setup --goal` & `--constraint`:** populate `PROJECT.md` goal and initial durable constraints right at setup time so the first `aiwa start` contains actionable work instead of template placeholders.
- **Ergonomic `aiwa task-add`:** `--evidence` is now optional for non-Done (`Open` / `In progress` / `In review`) tasks (defaulting to `Pending`), while still required when marking a task `Done`.
- **Decision scope tip on `aiwa close`:** prints `[decision persisted to PROJECT.md]` when `--persist-decision` is used, or a 1-line tip when `--decision` is session-scoped.
- **Zero-argument `workflow_cli.py demo`:** uses an auto-cleaned temporary SQLite DB when `--db` is omitted for `demo`.

## 1.4.0 (2027-01-02)

- **First-class durable decisions (`--persist-decision`):** `aiwa close --persist-decision` idempotently records dated decisions under `## Decisions and constraints` in `PROJECT.md`; `aiwa start` surfaces both the latest handoff `Decisions:` and all active `PROJECT.md` constraints across unlimited subsequent sessions (even when later sessions close without `--decision`), and `aiwa handoff-log` displays recorded decisions in default text output.
- **Existing Git repository safety guard (`aiwa setup`):** refuses initializing a new workspace inside an existing `.git` code repository unless `--allow-in-git` is explicitly passed, preventing accidental untracked workspace folders inside code repos.
- **Smart `aiwa start` dirty-tree signal:** distinguishes tracked source modifications from untracked generated cache artifacts (`__pycache__/`, `.pytest_cache/`, `*.pyc`, `node_modules/`, `.DS_Store`) so running tests no longer triggers false-alarm staleness warnings.
- **Structured `--json` errors & richer `aiwa demo`:** CLI errors under `--json` (including `--strict-evidence` failures) return structured `{"ok": false, "error": "..."}` JSON; `aiwa demo` populates a realistic Goal, persists `ARCH-01`, and prints the actual `aiwa start` briefing picked up by Model B.

## 1.3.4 (2027-01-02)

- **Blank-line multiline `access:` & meeting brief hardening:** `wiki_tool.py`, `mobile_server.py`, and `cos/meeting_brief.py` now strip inline and multiline `access:` blocks even across internal blank lines, and `meeting_brief.py` sanitizes `access:` before keyword matching and excerpt extraction.
- **Git origin `.git` suffix normalization:** `is_valid_checkout()` accepts equivalent `https://github.com/<owner>/<repo>.git` remotes when matching `--github https://github.com/<owner>/<repo>` during `aiwa setup --checkout`.
- **Track A CLI guidance in `templates/AGENTS.md`:** `aiwa-start`, `aiwa-note`, and `aiwa-close` explicitly instruct agents with shell access to invoke `aiwa start` / `aiwa close` so evidence checks, staleness warnings, and archival run deterministically.

## 1.3.3 (2027-01-02)

- **Security hardening (top-level sensitivity & multiline `access:`):** `wiki_tool.py`, `cos/meeting_brief.py`, and `mobile_server.py` now parse strictly zero-indented top-level `sensitivity:` keys (blocking nested metadata spoofing) and strip complete multiline `access:` blocks in agent context slices.
- **Confidential eval loopback enforcement:** `aiwa_eval/harness.py` strips any non-loopback `OLLAMA_HOST` before invoking local Ollama.
- **Voice-to-Action boundary hardening:** `vta/writer.py` validates canonical project slugs and `10 Projects/` containment with atomic `tempfile` + `os.replace` writes; `vta/triage.py` defaults missing extractor `autonomy_level` to `B` (fail-closed).
- **Fixed Python 3.12 `--help` crashes & escaped-pipe tasks:** escaped `100%%` in `chief_of_staff.py`, `voice_to_action.py`, `sub_manager.py`, and `vault_guard.py`; added escaped-pipe `\|` splitting to `cos/gtd.py` and `mobile_server.py`; added `tests/test_security_and_help_regressions.py`.
- **Git archive portability & self-healing `setup`:** `init` writes `.gitkeep` into all 6 canonical directories so Git commits/archives preserve empty folders; `setup` safely recreates missing canonical directories on restored workspaces without touching existing files.
- **Interrupted-session staleness detection (`aiwa start`):** `aiwa start` now checks if project files or a linked Git checkout changed after the last `HANDOFF.md` and emits an explicit `WARNING:` (and structured `staleness` field in `--json`).

## 1.3.2 (2027-01-02)

- **Strict fail-closed sensitivity filtering across all wiki readers:** `mobile_server.py`, `cos/meeting_brief.py`, and `guard/search_stage.py` now parse full YAML frontmatter (no 1024-byte truncation), reject unclassified/missing frontmatter, exclude `raw/` and generated `index.md`, and strip `## Backlinks` in mobile snapshots.
- **Mobile Companion Core `TASKS.md` support:** `_read_open_tasks()` now reads Core 5-column `10 Projects/<slug>/TASKS.md` tables (skipping `Example` and `Done` rows) in addition to root checkboxes.
- **Atomic exclusive writes & `aiwa status` usability:** `write_verified_text(overwrite=False)` now writes via temp file + `os.fsync` + `os.link`; `aiwa status` falls back to the sole project when `ACTIVE_PROJECT` is unset.
- **Honest GWS readiness & fixed catalog commands:** `gws_bridge.detect_status()` reports `ok: true` only when standalone OAuth is configured; fixed `corp_edition.py hybrid-check` flags (`--personal-dir`) and Worker credential prerequisites in `catalog/modules.json`.

## 1.3.1 (2027-01-02)

- **True atomic per-file writes:** `write_verified_text` now writes to a sibling temporary file with `os.fsync` + `os.replace` before readback verification.
- **Checkout-first & validated `--evidence` verification:** `verify_evidence()` now checks the validated project Git checkout (`is_valid_checkout`) FIRST for files, directories, and commits, reports `matchedRoot` (`checkout` | `workspace`), handles bare names (`LICENSE`, `Makefile`, `20 Library`) and paths with spaces, and adds `aiwa close --dry-run`.
- **Core `TASKS.md` interoperability fixes:** `modules/personal-chief-of-staff/cos/gtd.py` now detects Core's 5-column `Task | Owner | Evidence | Status | Next action` header and skips the `Example` placeholder row; `modules/voice-to-action/vta/writer.py` appends Core-compatible 5-column rows when a task table exists; `modules/mobile-companion/mobile_server.py` excludes `raw/` and skips `confidential`/`secret` pages in wiki snapshots.
- **Optional `aiwa_eval` decoupling:** Core CLI starts cleanly even if `aiwa_eval` is removed.
- **Catalog & docs parity:** synced `catalog/modules.json` (`1.4.0`, `v1.3.1`, 21 entries including `aiwa-eval`), fixed broken Session Hub / GWS Bridge / Vault / Corp Edition catalog commands, aligned 53-command count and 5 daily commands (`demo`, `setup`, `status`, `start`, `close`).

## 1.3.0 (2027-01-02)

- **Clean `aiwa/` Python package:** moved all 24 flat top-level modules (`deploy`, `integrations`, `markdown_docs`, `status_cards`, `workspace_ops`, `release_dist`, `skills_bundle`, etc.) inside the `aiwa/` package while preserving `aiworkspace.py` at repo root as a zero-install launcher shim (`python3 aiworkspace.py ...`). Zero flat-module pollution in `site-packages`.
- **Real `--evidence` verification in `aiwa close`:** checks local files (`verified_file`), directories (`verified_dir`), and Git commits inside the project's registered checkout outside the workspace first (`verified_commit`), recognizes all 6 canonical workspace folders (`00 Inbox/`..`99 System/`), marks URLs/`PR #N` as `external_ref`, writes the check status directly into `HANDOFF.md` (`[checked: ...]` / `[unverified: ...]`) and plain-text CLI output, and adds `--strict-evidence` + `--allow-external-evidence`.
- Removed off-topic `chess-offline` and `travel-card-offline` mobile-companion examples, keeping `focus-scratchpad-offline` as the single workspace plugin example (PR #134).
- Added explicit **Product Scope & Non-Goals** charter (`CONTRIBUTING.md`, `modules/README.md`), automated CI example budget & off-topic guard (`tests/test_public_hygiene.py`), and **Pre-Release Scope Audit** checklist (`docs/RELEASE-DISTRIBUTION.md`).

## 1.2.0 (2026-12-28)

- Added **Portable Integration Hub (Beta)** (`modules/integration-hub/`) and **Dynamic Workflows (Beta)** (`modules/dynamic-workflows/`) with Shadow Mode default, No-PAYG local offload, and cross-model critic (PR #117).
- Added `check-expiry` renewal cards and `renew_url`/`scopes` metadata to **Vault & Secrets Guard** (PR #118).
- Added **Mobile Companion Bridge (Beta)** (`modules/mobile-companion/`) with Protocol v1 bridge, `aiwa://pair` QR onboarding, offline wiki snapshot, and an offline workspace plugin example (Focus Scratchpad; PR #119, #121).
- Added read-only **`aiwa status`** and **`aiwa note-list`** CLI subcommands (PR #122).
- Added 10-second zero-setup **`aiwa demo`** walkthrough, removed internal jargon from public `--help` and `docs/CLI-REFERENCE.md`, and fixed `latestHandoff` date/result parsing in `aiwa status` (PR #123).
- Added **AIWA Corporate Edition (Beta)** (`modules/corp-edition/`) for Corporate LLM Gateways with hybrid personal+corporate coexistence (`hybrid-check`) and loopback OpenAI/Anthropic-compatible DLP & policy proxy (`corp_proxy.py`) with incremental SSE streaming (PR #124, #125, #126, #128).
- Added **Session Hub & Multi-Backend Chat (Beta)** (`modules/session-hub/`) and **Portable GWS Bridge (Beta)** (`modules/gws-bridge/`), and modularized core Python modules (`aiworkspace.py`, `skills_mirror`, `release_dist`, `integrations`, `llm_router`) into clean, maintainable files (PR #127, #129, #130, #131).
- Highlighted the 5 core daily commands (`demo`, `setup`, `status`, `start`, `close`) in `aiwa --help` and `docs/CLI-REFERENCE.md`, and synced `README.md` with all 16 DIY modules.

## 1.1.0 (2026-12-22)

- Added machine-readable modules catalog (`catalog/modules.json`), extraction roadmap backlog (`docs/ROADMAP-MODULES.md`), and `CONTRIBUTING.md` (PR #103, #104).
- Added **AI Subscription Manager v1 (Beta)** under `modules/finops-registry/` (`sub_manager.py`, 6 local CLI log collectors, `0600` SQLite WAL telemetry, renewal alerts, and honest Measured/Estimated/Unavailable ROI reports; PR #106).
- Added **Vault & Secrets Guard v1 (Beta)** under `modules/vault-and-secrets-guard/` (read-only secrets auditor, fail-closed sanitized search staging, and `age` vault wrapper; PR #107).
- Added **Personal AI Chief of Staff v1 (Beta)** under `modules/personal-chief-of-staff/` (GTD over `TASKS.md`, draft-first bilingual Commitments Radar, and Pre-Meeting 1-Pagers; PR #108).
- Added **Voice to Action v1 (Beta)** under `modules/voice-to-action/` (`0600` secret-scrubbed immutable transcript ledger, A/B/C triage, read-only workspace fact-checker, and idempotent digests; PR #109).
- Updated project branding copy to the recursive AIWA acronym and "Open-Source AI Workspace" wording (PR #110).
- Added standalone local-first multi-provider evaluation harness **`aiwa eval`** (`aiwa_eval/`, `docs/EVAL.md`) with passive prod-eval, rolling drift detection, and confidential local-only isolation (PR #111).
- Aligned module contract docs across `modules/second-brain-wiki/`, `modules/sync-and-factory/`, and `modules/llm-router/`, added synthetic `modules/second-brain-wiki/examples/sample-wiki/` fixtures with offline tests, and cross-linked `aiwa eval` in `modules/README.md` (PR #112).
- Added the `@aiwacommunity` Telegram community group link to `README.md` (PR #114).

## 1.0.0 (2026-12-20)

- Promoted `1.0.0rc1` to GA `1.0.0` with strict sensitivity tier ordering and defense-in-depth gates in `modules/llm-router/` (PR #99) and verified public launch at `aiwa.build`.
- Added the 60-second local-first quick start, eight core principles, and DIY modular catalog (`README.md`, `modules/README.md`) alongside automated public hygiene checks (`tests/test_public_hygiene.py`) and SHA-256-verified `gitleaks 8.30.1` CI scanning (`.gitleaks.toml`, `.github/workflows/ci.yml`).
- Added all 6 standalone opt-in DIY modules under `modules/` with synthetic examples and offline test suites:
  - `modules/llm-router/` — zero-dependency dynamic multi-provider + `$0` local Ollama router with fail-closed sensitivity gates, no-OAuth-proxy CLI lane isolation, 92% quota fuse, node pause failover, and 30-day SQLite ROI scoring.
  - `modules/finops-registry/` — source-cited pricing/limit YAML validator and monthly/annual AI TCO rollup.
  - `modules/second-brain-wiki/` — Markdown knowledge base (`raw/`, `atoms/`, `wiki/`) with automatic backlinks, deterministic index, secret linter, and fail-closed agent context slicing.
  - `modules/telegram-inbox-worker/` — Cloudflare Worker (Workers Free) capturing private text, optional Whisper voice notes, and forwarded tasks into `00 Inbox` with KV idempotency and secret scrubbing.
  - `modules/github-mcp-proxy/` — OAuth 2.1 + PKCE Cloudflare Worker providing scoped feature-branch & PR access while blocking direct pushes to `main`, merges, and deletions.
  - `modules/sync-and-factory/` — multi-host sync recipes (Google Drive, Syncthing, iCloud, Obsidian + Working Copy) and the portable `aiwa-build` Software Factory `SKILL.md` package.

## 0.9.0rc1

- Added 1.0 external acceptance release gate (`docs/EXTERNAL-ACCEPTANCE.md` Section 4), updated `README.md` package/docs map, and added end-to-end release readiness tests (`tests/test_v1_release_readiness.py`).

- Added read-only `handoff-log` (`--since`, `--until`, `--query`, `--blockers-only`, `--include-snapshots`, `--limit`, `--shareable`) for inspecting a project's active and archived handoff history without leaking machine-local paths, and hardened `90 Archive/<slug>/` handoff and project-snapshot rotation/traversal with calendar-date validation and monotonic numeric sequence ordering (`-2` before `-10`, `HANDOFF-YYYY-MM-DD.md` before `-2`).
- Added read-only `deploy-status` for per-project `DEPLOY.json` inspection, opt-in local target verification (`--check-local`), shareable path/URL redaction (`--shareable`), and source promotion preflight (`--source`, `--commit`, `--require-promotion-ready`), while hardening static-site deployment against symlinked path ancestors, duplicate JSON keys, invalid calendar dates, and workspace-internal or relative recorded `targetDir` entries.
- Added safe archived project inspection and restoration (`project-restore`, `list_project_archives`, `restore_project`) with snapshot SHA-256 verification, numeric sequence ordering, `--list` and `--dry-run` previews, optional `--select` and `--checkout` re-registration, cross-device `EXDEV` staging, and transactional rollback on failure.
- Added signed release distribution helpers (`release-manifest`, `release-verify`, `release_dist.py`, and `docs/RELEASE-DISTRIBUTION.md`) with canonical `SHA256SUMS` generation, OpenSSH `ssh-keygen -Y` detached signing and verification (`aiwa-release-v1` namespace), wildcard-principal rejection, unlisted-artifact detection, and offline `.whl` `RECORD` / `.tar.gz` archive safety checks.
- Added multi-host sync discovery (`discover-sync`, `doctor --sync-search-root --sync-provider`, `docs/MULTI-HOST-SYNC.md`), operator-scoped milestone and dependency cycle rollups (`milestones` and scoped `report --project --scope --milestone`), and read-only HTTPS preview re-verification (`preview-verify`).
- Added read-only project task inspection and filtering (`task-list` with `--status`, `--open-only`, `--owner`, `--query`, `--shareable`, and duplicate-row detection), active/sole-project slug resolution across `task-list`, `task-add`, and `task-update`, and strict task-table validation on updates.
- Added safe project archiving (`project-archive`), read-only cross-archive voice session lookup (`voice-lookup`), idempotent readback-verified WP58 receipt commands (`inbox-ack`, `inbox-result`), and structured `doctor --json --hints` repair guidance.
- Added exact-head WP58 lookup (`inbox-lookup`), per-project inbox settings (`inbox-config`), shareable phone status cards (`status-card`, `status-index`), portable skills bundles, read-only drift verification, and versioned Markdown mirrors (`skills-bundle`, `skills-install`, `skills-verify`, `skills-mirror`, `skills_mirror.py`), session `close` and non-destructive `upgrade`, `aiwa` console packaging (`pyproject.toml`), and frozen v1 schema migration and quickstart parity suites (`docs/SCHEMAS-V1.md`).

## 0.5.0

- Added idempotent voice-to-text handoff recording (`voice-handoff`) with durable session ID validation, escaped-pipe Markdown table insertion, Unicode line-control guards, partial-write recovery, and archived-session replay protection.
- Added an opt-in static-site preview and gated production promotion pipeline (`deploy-preview`, `deploy-promote`, and `deploy.py`) requiring deterministic SHA-256 build manifests, local directory or HTTPS readback proof (`--verify-url`), managed target-directory replacement guards, rollback backup preservation, and `DEPLOY.json` validation in `check`.
- Added read-only WP58 inter-assistant handoff discovery (`inbox-check`) with paginated PR and comment lookup, strict one-line `WP58 ACK` / `WP58 RESULT` parsing, and repository commit verification before marking handoffs completed.
- Added deterministic session and task CLI helpers (`start`, `note`, `handoff`, `task-add`, `task-update`) preserving existing line endings, trailing notes tables, and fenced Markdown examples.
- Hardened `review-handoff` CI normalization via `integrations.summarize_checks`, shared Unicode single-line validation across handoff inputs, and bounded `pr-queue` pagination cleanly at `MAX_PR_QUEUE_LIMIT = 1000`.

## 0.4.0

- Added versioned project metadata (`project.json`), active project selection (`select` / `99 System/ACTIVE_PROJECT`), machine-local Git checkout tracking outside synced folders (`checkout-path`), dated handoff archiving (`archive-handoff`), and optional `CLAUDE.md` generation (`--claude-md`).
- Expanded `doctor` with pending-handoff diagnostics, local Google Drive discovery (`--discover-drive` and `discover-drive`), and optional remote GitHub access checks (`--github --check-remote`), plus an assistant compatibility guide (`docs/ASSISTANTS.md`).
- Added Google Docs support for tables, inline elements, table-of-contents blocks, multi-tab selection (`--tab`, `--all-tabs`), structural preservation checks on `docs-append`, and explicit HTTP 401/403/404 error messages.
- Added a read-only cross-repository GitHub pull request queue (`pr-queue`) that surfaces per-repository permission failures alongside verified PR heads.
- Added cross-project task and handoff summaries (`summary`) with strict 5-column Markdown task-table parsing and escaped-pipe support, recoverable PR review handoffs (`review-handoff`) that archive prior meaningful handoffs before updating, and idempotent status reports (`report --write-inbox` / `--output`) that distinguish failing, pending, passing, and unverified CI outcomes per PR head while preserving partial results.
- Documented opt-in local scheduled reporting (`docs/SCHEDULED-REPORTS.md`), synthetic voice-to-text handoff verification (`docs/VOICE-HANDOFF.md`), and a clean-install `v0.2.0` vs `main` rehearsal (`docs/CLEAN-INSTALL-REHEARSAL.md`).

## 0.2.0

- Added a read-only setup doctor for local Drive paths and Git availability.
- Added a repeatable setup command that preserves existing project files and refuses a conflicting repository link. It can also clone or verify a checkout in the same command.

## 0.1.0

- Initial English-language local starter.
- Added workspace initialization, project creation, and a read-only layout check.
- Included a two-chat exercise to demonstrate a verifiable handoff.
- Added a Google Drive desktop sync workflow and GitHub repository linking and cloning.
- Added an English walkthrough for a pull request handoff and a versioned roadmap.
- Added Google Docs plain-text read, revision-guarded append, and readback.
- Added a read-only GitHub PR head and CI report.
- Licensed the public starter under MIT.
