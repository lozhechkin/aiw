# Project Constitution — <project-slug>

- **Owner:** <name>
- **Created:** YYYY-MM-DD
- **Sensitivity:** public | personal | confidential
- **Runtime tier:** native-script | edge-local | standalone-product

## 1. Goal & Target Audience
- Who uses this and what concrete pain does it eliminate?
- What is explicitly **out of scope** for v1?

## 2. Economics & LLM Routing
- Allowed model lanes (`http_local`, `http_prepaid_api`, `cli_subscription`).
- Hard monthly budget cap (`$0` / `$N`), PAYG allowed? (`false` by default).

## 3. Architecture & Runtime
- Repository URL (kept outside synced folders).
- Hosting / storage / deployment target (e.g. local CLI, Cloudflare Pages/Workers/R2).

## 4. Verification & Rollback
- Automated test command (`python3 -m unittest ...` / `npm test`).
- Secret scanning (`gitleaks`).
- Preview verification before production switch (`aiwa deploy-preview` -> `aiwa deploy-promote`).

## 5. Autonomy Matrix (A / B / C)
- **Level A (autonomous):** implementation, tests, docs, non-breaking fixes, PRs on feature branches.
- **Level B (ask owner first):** new spend, external integrations, changing security/CI rules, public launch.
- **Level C (owner only):** billing, registrar purchases, OAuth consent, production secrets.
