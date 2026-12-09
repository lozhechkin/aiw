# Voice-to-text handoff workflow

AIWA supports passing decisions and next steps from a short spoken session (`"AIWA close"` / «Айва, закрыть») into a later text chat through the standard project files (`PROJECT.md`, `TASKS.md`, and `HANDOFF.md`) without committing raw audio or full voice transcripts to Git.

## Procedure

You can record a verified voice handoff directly with the CLI (which enforces durable ID uniqueness, escaped-pipe Markdown formatting, partial-write recovery, prior-handoff archiving, and readback verification):

```bash
python3 aiworkspace.py voice-handoff "$workspace" demo \
  --id VH-20261209-8d41c2f7 \
  --decision "Store only verified summaries and the durable voice ID in project files." \
  --next-action "Draft the static preview checklist in text chat." \
  --json
```

If you are working from a client without shell access, follow the same rules manually:

1. **Assign a durable voice session ID.**
   Include or generate a short, unique token for the spoken turn (for example, `VH-YYYYMMDD-<8-hex>` or a UUID) so a later text reader or retried delivery can match the exact handoff.
2. **Check for an existing delivery before writing (idempotent retry guard).**
   Read `10 Projects/<slug>/TASKS.md` and `10 Projects/<slug>/HANDOFF.md` first:
   - Match the exact session ID in the task row and in the handoff’s verified result. Check each existing record against the supplied outcome, decision, and next action before writing either file. Stop on conflicting data or duplicate rows and preserve the files for reconciliation.
   - If only one matching record exists, complete the missing record and read both back. Keep the matching record intact.
   - If the durable ID is already recorded with the same verified outcome, decision, and next action, **reuse the existing entry** without appending a duplicate row in `TASKS.md` or rotating `HANDOFF.md`.
   - If `HANDOFF.md` holds an earlier verified milestone with a different outcome, run `python3 aiworkspace.py archive-handoff "$workspace" <slug>` before replacing `HANDOFF.md`.
3. **Record the verified voice summary on close (`AIWA close` / «Айва, закрыть»).**
   - In `10 Projects/<slug>/TASKS.md`, add or update one row containing the durable ID, recorded decision, owner, file readback evidence, status, and next action.
   - In `10 Projects/<slug>/HANDOFF.md`, fill `- Date:`, `- Last verified result:` (naming the durable ID), `- Evidence:`, `- Decisions:` (the spoken decision in plain text), `- Open questions or blockers:`, and `- Next action:`.
   - Read both files back from disk and run `python3 aiworkspace.py check "$workspace"`. If the voice client only produces text output without Drive write access, paste the prepared blocks into `TASKS.md` and `HANDOFF.md` in the synced folder and confirm sync.
4. **Continue in a clean text chat (`aiwa-start`).**
   Open a new text conversation with no pasted transcript from the voice session. Point the assistant at the workspace (`AGENTS.md` and `10 Projects/<slug>/{PROJECT.md,TASKS.md,HANDOFF.md}`). Verify that it reports the durable ID, recorded decision, and next action from the saved files alone.

## Synthetic fixture rehearsal (offline — not a live mobile voice test)

> **Scope label:** The record below is an **offline synthetic transcript fixture rehearsal** executed against disposable local project files and an isolated second-context reader. It is **not** a live mobile microphone, speech-to-text (ASR), or cloud Drive sync test.

- **Synthetic spoken transcript input:**
  ```text
  AIWA, project demo, voice handoff ID VH-20261209-8d41c2f7. We decided to store only verified summaries and the durable voice ID in project files rather than committing raw audio or transcripts. Next action: draft the static preview checklist in text chat. AIWA close.
  ```
- **Pass 1 — Save to disposable project files (`demo`):**
  - Initialized a fresh disposable workspace (`python3 aiworkspace.py setup "$workspace" demo`).
  - Recorded `VH-20261209-8d41c2f7`, the transcript-retention decision, and next action in `10 Projects/demo/TASKS.md` and `10 Projects/demo/HANDOFF.md` without storing `voice-transcript.txt` inside the workspace.
  - Verified layout and parsed fields with `python3 aiworkspace.py check "$workspace"` (`Workspace layout is valid (1 project(s)).`) and `python3 aiworkspace.py summary "$workspace" --json` (`taskTotals.done = 1`).
- **Pass 2 — Clean second-context readback (`aiwa-start`):**
  - Opened an isolated read-only second context with zero access to the first session's prompt or transcript, reading only `AGENTS.md` and `10 Projects/demo/{PROJECT.md,TASKS.md,HANDOFF.md}`.
  - Extracted from saved files alone:
    - **Durable ID:** `VH-20261209-8d41c2f7` (`HANDOFF.md` lines 4 and 6; `TASKS.md` line 6).
    - **Decision:** `Store only verified summaries and the durable voice ID (VH-20261209-8d41c2f7) in project files rather than committing raw audio or transcripts.` (`HANDOFF.md` line 6; corroborated in `TASKS.md` line 6).
    - **Next action:** `Draft the static preview checklist in text chat.` (`HANDOFF.md` line 8; `TASKS.md` line 6).
- **Pass 3 — Retry with the same durable ID (`VH-20261209-8d41c2f7`):**
  - Re-submitted the identical synthetic transcript (`VH-20261209-8d41c2f7`) against the same workspace following Step 2 above, and ran `python3 aiworkspace.py archive-handoff "$workspace" demo` twice:
    - **Duplicate task row created:** **No** (`TASKS.md` kept `1` recorded task row because `VH-20261209-8d41c2f7` already matched both `TASKS.md` and `HANDOFF.md`; note that `aiworkspace.py` itself does not enforce task-ID uniqueness if a writer skips Step 2 and appends blindly).
    - **Duplicate archive file created:** **No** (`archive-handoff` printed `Handoff already archived: .../90 Archive/demo/HANDOFF-2026-12-09.md` on the repeat and left a single archive file).

## Real mobile voice test checklist (separate manual acceptance)

The synthetic fixture rehearsal above does **not** verify live audio capture or mobile sync. A real mobile voice test still requires owner verification of:

1. **Speech recognition fidelity:** Speaking `"AIWA close"` or «Айва, закрыть» plus a short project slug and identifier over a real mobile microphone and confirming the client transcribes the command and decision accurately.
2. **Mobile connector or manual save path:** Confirming either authorized Drive writeback from the mobile client or manual paste into `TASKS.md` and `HANDOFF.md` followed by Google Drive desktop sync to the workstation.
3. **Cross-device pickup:** Running `aiwa-start` on the desktop workstation after sync completes and confirming the desktop client reads the synced mobile update without chat forwarding.
