# AIWA Module: Dynamic & Local LLM Router

A zero-dependency Python 3.9+ routing engine that ranks `$0` local Ollama nodes, prepaid subscription APIs, official CLI subscription lanes, and opt-in PAYG backends per request — with fail-closed data sensitivity gates and hard quota circuit-breakers.

## Why use it

- **Save frontier quotas for hard work:** Low-complexity tasks (`aiwa-fast`, `aiwa-local`) automatically prefer `$0` local models while `aiwa-smart` / `aiwa-code` rank frontier backends highest.
- **Fail-closed privacy:** Requests marked `secret` (or any unrecognized sensitivity class) are never routed. `personal`, `workspace-private`, and `confidential` requests only reach `trusted_pool: true` backends with sufficient `max_sensitivity`.
- **Automatic failover on pause or quota fuse:** If a local laptop node is paused (`state: "paused"`) or a cloud subscription hits its hard fuse (`>= 92%` worst-window utilization), traffic falls over deterministically to the next healthy backend.
- **No illegal OAuth proxying:** CLI subscription backends (`policy_status: cli-only-no-proxy`) are strictly blocked for `http_proxy` callers and only eligible when `caller_mode == "cli_worker"`.

## 60-second quick start

```bash
# 1. Validate the example pool config
python3 modules/llm-router/llm_router.py validate \
  --pool modules/llm-router/llm-pool.example.yaml

# 2. Plan a low-complexity route (prefers $0 local node; skips paused node-b)
python3 modules/llm-router/llm_router.py plan \
  --pool modules/llm-router/llm-pool.example.yaml \
  --quotas-json modules/llm-router/quotas.example.json \
  --profile aiwa-fast

# 3. Plan a high-complexity CLI worker route as structured JSON
python3 modules/llm-router/llm_router.py plan \
  --pool modules/llm-router/llm-pool.example.yaml \
  --quotas-json modules/llm-router/quotas.example.json \
  --profile aiwa-smart \
  --caller-mode cli_worker \
  --lanes http_local,http_prepaid_api,cli_subscription \
  --json
```

## Multi-objective scoring

Each backend that passes all compliance, sensitivity, node-health, context-length, cooldown, and quota-fuse gates receives a deterministic score:

`score = (w_q * quality + w_l * latency + w_u * quota_efficiency + w_c * cost_preference) * reliability_15m * weight`

- **Complexity-aware weights:** `low` favors cost/latency (`$0` local nodes win); `high` favors capability (`w_q = 0.60`).
- **Subscription utilization & ROI boost:** Optional 30-day SQLite telemetry (`provider_usage_daily`) gently boosts under-utilized fixed-cost subscriptions so prepaid capacity is not wasted, while never overriding safety or quota fuses.
- **Laplace-smoothed reliability:** Recent 15-minute failures degrade a flaky backend smoothly before a full cooldown kicks in.

## Prerequisites

- Python 3.9+ standard library only (zero external dependencies).
- Optional local Ollama / llama.cpp / vLLM node or prepaid API / CLI lanes.

## Security and removal

- Keep your real `llm-pool.yaml` outside synced public repositories (for example `~/.config/aiwa/llm-pool.yaml`). This module never reads API keys or prompt contents.
- **Upgrade:** `git pull` inside your `aiw` clone; your external `llm-pool.yaml` stays untouched.
- **Remove:** Simply stop invoking `llm_router.py` and optionally delete `~/.config/aiwa/llm-pool.yaml`; AIWA Core continues working untouched.

Return to the [AIWA README](../../README.md).
