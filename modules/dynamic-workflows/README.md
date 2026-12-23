# AIWA Dynamic Workflows — Public Beta (`modules/dynamic-workflows`)

A portable, zero-dependency Python + SQLite (`0600` WAL) multi-provider DAG orchestrator with **Shadow Mode by default**, **No-PAYG enforcement**, **cross-model independent critic verification**, **`$0` local Ollama offload**, and **automatic provider failover**.

## Why it exists

Running every step of an engineering task through a single model burns scarce quotas and lets an agent grade its own homework. Dynamic Workflows decomposes tasks into verifiable DAGs where:

- **Routine and confidential steps** route to `$0` local models (`local_ollama`).
- **Parallel branches** execute concurrently via `ThreadPoolExecutor`.
- **Cross-model critics** are strictly prohibited from running on the same provider as the implementer.
- **Fail-closed safety** refuses to imitate success when no `step_runner` is configured unless `--dry-run` is explicitly passed.

## Prerequisites

- Python 3.9+ standard library only (zero external packages).
- Zero personal infrastructure dependencies. Plug in any `step_runner(wf, step) -> dict` callback (CLI wrappers for Codex, Claude Code, Gemini, Ollama, etc.) for live execution.

## 60-second quick start

```bash
# 1. Run the reproducible multi-provider Diamond DAG demo (explicit dry-run)
python3 modules/dynamic-workflows/workflow_cli.py --db /tmp/aiwa-wf-demo.db demo

# 2. Plan a Shadow Mode workflow (default: zero side effects on run)
python3 modules/dynamic-workflows/workflow_cli.py --db /tmp/aiwa-wf-demo.db plan \
  --project demo-app \
  --goal "Verify Shadow Mode default" \
  --quotas-json modules/dynamic-workflows/examples/quotas.example.json

# 3. Inspect persisted workflow state and cross-model critic assignment
python3 modules/dynamic-workflows/workflow_cli.py --db /tmp/aiwa-wf-demo.db list
```

## Security & FinOps guarantees

1. **Shadow Mode default:** `plan` defaults to `--mode shadow` (zero execution side effects). Live execution requires explicit `--mode opt-in` plus a configured `step_runner`.
2. **Fail-closed dry-run guard:** Calling `run_workflow()` without a `step_runner` and without `dry_run=True` returns `{"ok": false, "code": "no_step_runner_configured"}` instead of faking success.
3. **No-PAYG:** Providers with `no_payg: false` or `tier: payg` are stripped at catalog ingestion and rejected even when explicitly pinned.
4. **Confidential local-only:** `--privacy confidential` routes strictly to `local_ollama` and transitions to `status: blocked` if no local node is online.
5. **Cross-model critic invariance:** Critic steps reject implementer pins at plan time and never fail over onto an implementer provider during escalation.
6. **Symlink-safe 0600 SQLite WAL + secret redaction:** Rejects symlinked DB/WAL files and scrubs secret-like tokens from outputs and errors.

## Current Beta limitations

- Live CLI runners (`codex`, `claude`, `gemini`, `ollama`) are intentionally pluggable via Python `step_runner` callbacks rather than hardcoded to one vendor's CLI flags.
- Default auto-execution mode (`--mode default`) is intentionally disabled in Public Beta.

## Upgrade and clean removal

- **Upgrade:** Pull the latest `lozhechkin/aiw` release.
- **Removal:** Delete your local workflow SQLite DB (`--db`) and `modules/dynamic-workflows/`; AIWA Core continues working unchanged.
