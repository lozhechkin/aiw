# AIWA Meta-Eval (`aiwa eval`)

`aiwa eval` is a zero-dependency, local-first evaluation harness for multi-provider AI setups (Ollama, Codex CLI, Claude CLI, Gemini CLI, Antigravity CLI). It answers three practical questions without burning paid API credits:

1. **Which installed provider actually performs best** on your real workload categories (`coding`, `critic`, `research`, `writing`, `confidential_local`)?
2. **Has a provider silently drifted** (`>= 10%` score drop vs. your rolling baseline)?
3. **Which paid subscriptions earn their keep** (`KEEP` / `REVIEW_DOWNGRADE` / `CANDIDATE_CANCEL` / `KEEP_LOCAL_ZERO_COST`)?

## Design Guarantees

- **Zero extra tokens for passive Prod-Eval (`aiwa eval prod`):** Reads an existing `workflows.db` (if present) in read-only mode to aggregate reliability, timeouts, first-pass completion, independent cross-model critic pass rates, and optional subscription costs (`--tco-registry`).
- **Surplus-only FinOps budget gate (`--budget surplus-only` default):** Never calls pay-as-you-go (PAYG) APIs (fail-closed allowlist). Local `ollama` (`$0`) is always eligible; cloud subscription CLIs run under `surplus-only` only when a supplied `--finops-json` snapshot marks `surplus_opportunity: true` (or pass `--budget local-only` / `--budget all`).
- **Confidential local-only isolation:** Cases with `privacy_class: "confidential"` or category containing `"confidential"` **never** leave `local_ollama` — neither during execution nor during pairwise judging.
- **Deterministic oracles + anti-bias blind judge:** Bundled `aiwa_eval/suites/starter_suite.json` uses deterministic checks (`regex_match`, `regex_absent`, `json_valid`, `verdict_expected`, `recall_keywords`, `max_chars`). Optional pairwise judging (`EvalHarness.blind_pairwise_judge`) randomizes A/B order and strictly rejects any judge matching either candidate provider.
- **Auditable non-mutating recommendations:** `aiwa eval recommend-router` and `aiwa eval report` emit structured JSON recommendations with `auto_applied: false` — they never silently mutate your routing config or cancel subscriptions.
- **Hardened local storage:** Results are stored in a symlink-safe `0600` SQLite WAL database (`~/.local/state/aiwa/eval.db` by default), with automatic secret redaction (including full PEM key blocks) before persistence.

## Quick Start

```bash
# 1. Dry-run the bundled 15-case Golden Suite (zero provider calls)
aiwa eval run --budget local-only --dry-run

# 2. Run real local evaluation against Ollama ($0, 100% private)
aiwa eval run --budget local-only --local-model qwen3:14b --categories critic,confidential_local

# 3. Run cross-provider comparison on installed subscription CLIs
aiwa eval run --budget all --providers local_ollama,codex --categories critic

# 4. Check rolling model drift (>= 10% score drop alert)
aiwa eval drift --drop-threshold 0.10

# 5. Generate full executive report (prod-eval + golden scores + drift + router + subscription ROI)
aiwa eval report --tco-registry /path/to/tco-registry.yaml
```
