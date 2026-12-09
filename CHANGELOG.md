# Changelog

## Unreleased

- Added `voice-lookup` to locate and verify recorded voice-to-text handoffs by durable session ID across active `HANDOFF.md` and rotated `90 Archive/<slug>/HANDOFF-*.md` records while detecting missing, duplicate, or conflicting entries.
- Preserved exact raw `HANDOFF.md` bytes when archiving across `archive-handoff`, `handoff`, `voice-handoff`, `review-handoff`, and `deploy-*`, and preserved existing CRLF line endings in `TASKS.md` during `voice-handoff`.
- Added single-PR exact-revision WP58 handoff lookup (`inbox-lookup`) and persistent project inbox configuration (`inbox-config`) in `project.json` with `--dry-run`, `--show`, and `--disable`.
- Added phone-friendly shareable project status cards (`status-card`) and selected-project status indexes (`status-index`) with local-path redaction and separate observation vs. update dates.
- Added deterministic portable `SKILL.md` packaging (`skills-bundle`), verified local installation with conflict preservation (`skills-install`), and single-file Markdown bundle mirrors (`skills-mirror`).
- Added standard Python packaging (`pyproject.toml`, `aiwa` console entry point, and `aiwa_templates` wheel data), extracted pure Markdown helpers into `markdown_docs.py`, and added `close` and `upgrade` workspace lifecycle commands.
- Hardened static-site staging in `deploy.py` to preserve concurrent operator edits, retain POSIX serving permissions across directory replacement without broadening access, and clean up read-only retired backups safely.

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
