# Contributing to AIWA (`lozhechkin/aiw`)

Thank you for helping build an open, modular, vendor-independent personal AI Workspace.

## Core Design Principles

1. **Zero-dependency Core (`aiworkspace.py`):** AIWA Core MUST stay pure Python 3.9+ standard library only. Never introduce third-party Python packages into Core.
2. **Optional Modules (`modules/<name>/`):** Justified runtime dependencies (e.g., Node.js for Cloudflare Workers, optional `age` binary) are allowed inside opt-in modules as long as AIWA Core keeps working cleanly when the module is unconfigured or removed.
3. **Provider-Agnostic & Local-First:** Never lock features to a single AI vendor or require live paid API keys to run unit tests.
4. **Honesty & Transparency:** Separate measured data, estimates, and unavailable metrics. Never invent release dates or advertise planned modules as available.
5. **Public Hygiene & Security:** Zero personal data, emails, private hostnames, secrets, or hardcoded local paths (`/home/...`, `/Users/...`).

## Product Scope & Non-Goals

AIWA is a focused, vendor-independent **AI Workspace** toolkit. Every core command, module, and bundled example MUST directly serve the workspace workflow:
- **In scope:** cross-model handoffs & session continuity, Markdown knowledge/wiki bases, inbox/task capture, privacy-gated LLM routing, FinOps & subscription telemetry, secrets/vault hygiene, corporate LLM gateways, multi-device sync, and portable workspace bridges.
- **Explicit Non-Goals:** games, lifestyle widgets, travel cards, or general-purpose showcase mini-apps unrelated to managing an AI workspace.
- **Example budget (enforced in CI):** keep synthetic fixtures minimal. Interactive HTML/UI plugin examples under `modules/*/examples/` are capped at **at most 1 focused workspace example per module** (checked by `tests/test_public_hygiene.py`).

## 5-Point Community Module Contract

Before opening a PR for a new module (or proposing one in [GitHub Discussions](https://github.com/lozhechkin/aiw/discussions/categories/ideas)), verify all five requirements from [`catalog/modules.json`](catalog/modules.json):

1. **Clean hygiene:** Passes `gitleaks` and `tests/test_public_hygiene.py` with zero personal paths, emails, or credentials.
2. **Synthetic fixtures:** Includes realistic `*.example.yaml` / `*.example.json` files so anyone can test without private accounts.
3. **Self-contained offline tests:** Ships unit tests runnable without live cloud API keys or external network calls.
4. **Core isolation:** Leaving the module unused or deleting its folder never breaks `aiwa setup`, `aiwa check`, `aiwa doctor`, `aiwa start`, or `aiwa close`.
5. **Complete user scenario:** Documents at least one reproducible end-to-end user scenario plus install, upgrade, and removal instructions, and registers cleanly in `catalog/modules.json`.

## Local Development & Verification

```bash
git clone https://github.com/lozhechkin/aiw.git
cd aiw
git checkout -b feat/your-change

# Run the full offline Python test suite
python3 -m unittest discover -s tests

# Targeted integrity & hygiene checks
python3 tests/test_modules_catalog.py -v
python3 tests/test_public_hygiene.py -v
python3 tests/test_quickstart_parity.py -v
```

If you modify Node.js Cloudflare Worker modules (`modules/telegram-inbox-worker` or `modules/github-mcp-proxy`), also run `npm ci --ignore-scripts && npm test` inside that module folder.

## Pull Request Workflow

- Never push directly to `main`; open a PR from a feature branch (`feat/...`, `fix/...`, `docs/...`).
- Keep PRs focused and include tests for every bug fix or new capability.
- If you add or update a module, update [`catalog/modules.json`](catalog/modules.json) in the same PR so `tests/test_modules_catalog.py` passes cleanly.
- Looking for a place to start? Browse [open Issues](https://github.com/lozhechkin/aiw/issues), [`good first issue`](https://github.com/lozhechkin/aiw/labels/good%20first%20issue), or the [Module Extraction Backlog](docs/ROADMAP-MODULES.md).
