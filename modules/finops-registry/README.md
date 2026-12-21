# AIWA Module: FinOps, Pricing Registry & AI Subscription Manager

Zero-dependency Python 3.9+ standard-library FinOps toolkit (`sqlite3` WAL included in stdlib, 100% offline, zero network calls).

Combines two tools:
1. **`registry_check.py`** — Source-cited AI pricing/limit YAML validator and simple TCO rollup.
2. **`sub_manager.py` (AI Subscription Manager v1)** — Local CLI usage log scanner, hardened `0600` SQLite WAL telemetry store, pluggable quota snapshot importer (`quota-snapshot.schema.json`), renewal alerts, local `$0` model avoided-cost benchmarking, and honest Measured / Estimated / Unavailable ROI reports.

## Honesty & Privacy Invariants

- **Measured vs. Estimated vs. Unavailable:** Every report strictly separates observed local token counts (`measured`), API-equivalent benchmarks at verified rates (`estimated` — explicitly *not* presented as guaranteed cash savings), and missing logs/quotas (`unavailable`).
- **Zero fabricated FX or prices:** Multi-currency totals stay separated unless you pass explicit `--fx-rates`. Unknown models stay `unpriced`.
- **Zero prompt text retained:** Local log collectors (`codex`, `claude_ccusage`, `opencode`, `kimi`, `ollama`, `generic_jsonl`) read only timestamps, model IDs, and token counters.
- **No credential scraping:** Live quota windows enter strictly via the open `examples/quota-snapshot.schema.json` contract.
- **Hardened local storage:** SQLite WAL DB enforces `0600` file permissions and rejects symlinks (`O_NOFOLLOW`).

## 60-Second Offline Demo (AI Subscription Manager)

```bash
# Run the complete end-to-end demo on bundled synthetic fixtures (zero setup)
python3 modules/finops-registry/sub_manager.py demo

# Machine-readable JSON output
python3 modules/finops-registry/sub_manager.py demo --format json
```

## Real Local Workflow

```bash
# 1. Copy example registries to a private local folder outside Git
mkdir -p ~/.config/aiwa
cp modules/finops-registry/examples/subscriptions.example.yaml ~/.config/aiwa/subscriptions.yaml
cp modules/finops-registry/examples/rates.example.yaml ~/.config/aiwa/rates.yaml

# 2. Validate your subscriptions & verified API rates
python3 modules/finops-registry/sub_manager.py validate \
  --subscriptions ~/.config/aiwa/subscriptions.yaml \
  --rates ~/.config/aiwa/rates.yaml

# 3. Scan local CLI logs (pass whichever providers you use) into a 0600 SQLite WAL DB
python3 modules/finops-registry/sub_manager.py scan \
  --db ~/.local/share/aiwa/telemetry.db \
  --codex-dir ~/.codex/sessions \
  --ollama-log ~/.local/share/aiwa/ollama-usage.jsonl

# 4. Generate your 30-day ROI, renewal alerts & routing report
python3 modules/finops-registry/sub_manager.py report \
  --db ~/.local/share/aiwa/telemetry.db \
  --subscriptions ~/.config/aiwa/subscriptions.yaml \
  --rates ~/.config/aiwa/rates.yaml \
  --days 30 --format markdown

# Optional: privacy-bounded billing receipt filter (strict vendor-domain allowlist; drops subject & body)
python3 modules/finops-registry/sub_manager.py import-receipts \
  --file modules/finops-registry/examples/receipts.example.json \
  --allow-domain cloud-vendor.example.invalid
```

## Pricing Registry Validator (`registry_check.py`)

```bash
python3 modules/finops-registry/registry_check.py check \
  modules/finops-registry/limits-registry.example.yaml \
  --today 2026-12-19

python3 modules/finops-registry/registry_check.py tco \
  modules/finops-registry/tco-registry.example.yaml
```

## Upgrade & Clean Removal

- **Upgrade:** `git pull` inside your `aiw` clone; SQLite tables migrate additively without touching your YAML registries.
- **Remove:** Delete your local telemetry DB (`~/.local/share/aiwa/telemetry.db`) and private YAML files if desired; AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working untouched.

Return to the [AIWA README](../../README.md).
