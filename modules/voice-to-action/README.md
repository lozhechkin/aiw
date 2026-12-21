# AIWA Module: Voice to Action

Zero-dependency Python 3.9+ stdlib pipeline that turns spoken voice walks and raw transcripts into an **immutable `0600` transcript ledger**, **Autonomy A/B/C triaged items**, **bounded read-only workspace fact-checks**, **idempotent `TASKS.md` / `HANDOFF.md` updates**, and a **closed-loop follow-up digest**.

Builds cleanly on existing AIWA Core (`aiwa voice-handoff` / `aiwa voice-lookup`) while staying 100% independent of any specific voice client, speech-to-text engine, or LLM vendor.

## Core Safety & Privacy Invariants

- **Immutable `0600` ledger with secret scrubbing:** `raw-transcript.jsonl` and `session.json` reject symlinks (`O_NOFOLLOW`), enforce `0600` file permissions (`0700` directory), compute SHA-256 checksums, and scrub tokens/keys *before* writing a single byte to disk. Raw audio files are never copied into Git.
- **Read-only fact-check gate:** Before writing anything to `TASKS.md` or `HANDOFF.md`, every extracted item is checked read-only against your local workspace (`verified`, `unverified`, `mismatch`, `conflict`). Referenced files that do not exist (`mismatch`) and duplicate tasks (`conflict`) are held back automatically.
- **Autonomy A/B/C separation:** Only **Level-A** non-mismatch items are eligible for automatic workspace updates. **Level-B** decision forks (with 2–3 structured options) and **Level-C** owner-only actions (billing, domain purchase, OAuth consent, production secrets) are *never* auto-applied.
- **Dry-run by default + idempotent `--apply`:** `pipeline` and `apply` preview changes unless `--apply` is explicitly passed; re-running `--apply` with the same transcript writes zero duplicates (`VH-YYYYMMDD-<8hex>` IDs).

## 30-Second Offline Demo

```bash
python3 modules/voice-to-action/voice_to_action.py demo
python3 modules/voice-to-action/voice_to_action.py demo --format json
```

## Real Local Workflow (Text or Pluggable Local Whisper STT)

```bash
# 1. Dry-run from an existing transcript file
python3 modules/voice-to-action/voice_to_action.py pipeline \
  --ledger-dir ~/.local/share/aiwa/voice-ledger \
  --workspace ~/AIWorkspace \
  --default-project demo \
  --input-file ~/Downloads/walk-transcript.txt

# 2. Transcribe local audio via your own local Whisper CLI and apply eligible Level-A items
python3 modules/voice-to-action/voice_to_action.py pipeline \
  --ledger-dir ~/.local/share/aiwa/voice-ledger \
  --workspace ~/AIWorkspace \
  --default-project demo \
  --audio ~/Downloads/walk.m4a \
  --stt-cmd "whisper-cli --no-timestamps -m ~/.cache/whisper/ggml-small.bin -f {audio}" \
  --apply
```

You can also attach any local or cloud JSON extractor via `--llm-cmd` (receives transcript on stdin, outputs `{"items": [...]}`). Without `--llm-cmd`, Voice to Action runs a deterministic zero-dependency EN/RU extractor offline.

## Upgrade & Clean Removal

- **Upgrade:** `git pull` inside your `aiw` clone.
- **Remove:** Delete `~/.local/share/aiwa/voice-ledger` if unused; AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) and your `TASKS.md` / `HANDOFF.md` files remain completely untouched.

Return to the [AIWA README](../../README.md).
