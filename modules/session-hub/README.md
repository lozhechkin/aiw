# AIWA Provider-Agnostic Session Hub (Beta)

Switch between AI providers (`claude`, `codex`, `opencode`, `gemini-acp`, `omp`, loopback `gateway`, and `$0` `local` Ollama) inside the **same** thread without losing conversation history or per-provider session bindings.

## Why It Exists
Instead of locking your workflow into one AI IDE or paying 3–10x API markups by funneling subscription agents through a raw API proxy, Session Hub keeps your thread history in a local `0600` SQLite WAL store (`session-hub.db`) and dispatches turns through native CLI/ACP/SSH/gateway adapters.

## Quick Start
```bash
# 1. Inspect available local and SSH-configured backends
python3 modules/session-hub/session_hub.py backends

# 2. Create a vendor-neutral thread
python3 modules/session-hub/session_hub.py create --title "Release Review" --project demo --backend codex

# 3. Switch backend at any time (old binding is preserved and auto-restored on switch-back)
python3 modules/session-hub/session_hub.py switch <thread_id> claude

# 4. Export full thread history to portable Markdown
python3 modules/session-hub/session_hub.py export-md <thread_id>
```

## Cross-Node SSH Routing
Configure remote CLI hosts with strict host validation (prompts are passed strictly on `stdin`, never interpolated into remote shell args):
```bash
export AIWA_REMOTE_BACKEND_HOSTS="claude=workstation-a,opencode=worker-b"
```

## Security & Removal
- Zero third-party dependencies (Python 3.9+ stdlib only).
- Fail-closed secret pattern check on both input prompts and returned output.
- Removing `modules/session-hub/` never affects AIWA Core.
