# Interrupted three-item worklist resumption rehearsal (DEV-10)

This rehearsal exercises resuming a three-item project worklist in a fresh local session after an interruption using only AIWA's shipped `TASKS.md`, `HANDOFF.md`, and CLI commands (`setup`, `task-add`, `task-update`, `handoff`, `start`, `summary`, `check`).

## Scenario

- **Item A (`WORK-A`):** Finished locally before interruption (`Done` in `TASKS.md`).
- **Item B (`WORK-B`):** External result was already produced and recorded (for example, synthetic external receipt `EXT-B-20261209`), but the session was interrupted before `TASKS.md` was updated locally (`In Progress`).
- **Item C (`WORK-C`):** Still pending (`Open`).

## Reproducible commands

```bash
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT
export AIWORKSPACE_STATE_HOME="$tmp_dir/state"
workspace="$tmp_dir/AIWorkspace"

# Session 1 (pre-interruption state): A done, B externally finished but locally In Progress, C open
python3 aiworkspace.py setup "$workspace" demo
python3 aiworkspace.py task-add "$workspace" demo --task "WORK-A: Bootstrap layout" --owner AIWA --evidence "check passed" --status Done --next-action "Complete"
python3 aiworkspace.py task-add "$workspace" demo --task "WORK-B: Publish preview receipt" --owner AIWA --evidence "pending local reconciliation" --status "In Progress" --next-action "Reconcile external receipt EXT-B-20261209"
python3 aiworkspace.py task-add "$workspace" demo --task "WORK-C: Verify final summary" --owner AIWA --evidence "pending" --status Open --next-action "Run summary and close"
python3 aiworkspace.py handoff "$workspace" demo \
  --result "WORK-A finished; WORK-B external receipt EXT-B-20261209 recorded before interruption." \
  --evidence "10 Projects/demo/TASKS.md" \
  --next-action "Reconcile WORK-B locally and complete WORK-C." \
  --date 2026-12-09

# Session 2 (fresh process after interruption): read state, reconcile B, complete C, record handoff
python3 aiworkspace.py start "$workspace" demo --json
python3 aiworkspace.py task-update "$workspace" demo --task "WORK-B: Publish preview receipt" --status Done --evidence "Reconciled external receipt EXT-B-20261209" --next-action "Complete"
python3 aiworkspace.py task-update "$workspace" demo --task "WORK-C: Verify final summary" --status Done --evidence "summary --json verified 3/3 done" --next-action "Complete"
python3 aiworkspace.py handoff "$workspace" demo \
  --result "Reconciled WORK-B (EXT-B-20261209) and completed WORK-C (3/3 done)." \
  --evidence "10 Projects/demo/TASKS.md and summary --json" \
  --next-action "Ready for review." \
  --date 2026-12-09
python3 aiworkspace.py check "$workspace"

# Session 3 (idempotent second run): repeat reconciliation and completion -> zero duplicates
python3 aiworkspace.py task-update "$workspace" demo --task "WORK-B: Publish preview receipt" --status Done --evidence "Reconciled external receipt EXT-B-20261209" --next-action "Complete" --json
python3 aiworkspace.py task-update "$workspace" demo --task "WORK-C: Verify final summary" --status Done --evidence "summary --json verified 3/3 done" --next-action "Complete" --json
python3 aiworkspace.py handoff "$workspace" demo \
  --result "Reconciled WORK-B (EXT-B-20261209) and completed WORK-C (3/3 done)." \
  --evidence "10 Projects/demo/TASKS.md and summary --json" \
  --next-action "Ready for review." \
  --date 2026-12-09 --json
```

## Observed outcomes (synthetic local run)

- **After Session 1:** `start --json` reported `taskCounts: {open: 1, in_progress: 1, in_review: 0, done: 1}` and `openTasks` containing only `WORK-B` and `WORK-C`.
- **After Session 2:** `WORK-B` was reconciled in place (no duplicate row), `WORK-C` transitioned to `Done`, the pre-interruption `HANDOFF.md` was archived to `90 Archive/demo/HANDOFF-2026-12-09.md`, and `summary --json` reported `taskTotals.done == 3` with `openTasks == []`.
- **After Session 3 (repeat):** Every repeated `task-update` and `handoff` call returned `"updated": false`, `TASKS.md` and `HANDOFF.md` stayed byte-for-byte identical, and `90 Archive/demo/` kept exactly one archive file.
- Automated verification lives in `tests/test_rehearsals_batch2.py`.
