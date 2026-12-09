# Changelog

## Unreleased

- None yet.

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
