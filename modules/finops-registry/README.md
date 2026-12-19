# AIWA Module: FinOps & Pricing Registry

A zero-dependency Python 3.9+ validator for source-cited AI pricing/limit registries and a simple monthly/annual TCO calculator.

## Why use it

- **No hallucinated pricing:** Every active price or quota number in your registry must cite an `https://` URL, a non-future verification date, and a verbatim quote where the number appears in a price/limit position.
- **Expiration tracking:** Time-bounded promotional prices carry `valid_until`; once expired, the validator fails until you re-verify the price and archive the old row as `status: expired`.
- **Transparent TCO:** Track active monthly and annualized AI subscriptions, domains, and local hardware overhead in one plain YAML file without handing billing credentials to an AI agent.

## 60-second quick start

```bash
# 1. Validate the example source-cited pricing registry
python3 modules/finops-registry/registry_check.py check \
  modules/finops-registry/limits-registry.example.yaml \
  --today 2026-12-19

# 2. Compute your monthly and annualized AI TCO rollup
python3 modules/finops-registry/registry_check.py tco \
  modules/finops-registry/tco-registry.example.yaml

# 3. Machine-readable JSON output for dashboards or status reports
python3 modules/finops-registry/registry_check.py tco \
  modules/finops-registry/tco-registry.example.yaml --json
```

Return to the [AIWA README](../../README.md).
