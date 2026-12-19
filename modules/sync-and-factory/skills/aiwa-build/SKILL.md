---
name: aiwa-build
description: >-
  Personal AI Software Factory entry point: turn a raw product or automation
  idea into a lightweight Project Constitution, pick the simplest viable
  runtime, and execute via branch -> PR -> tests -> independent review ->
  preview-before-production without reinventing AIWA Core.
---

# aiwa-build

Use this skill when the user wants to design and build a new tool, website, bot, or automation inside an AIWA workspace.

## Workflow

1. **Assess ambiguity and error cost (no boilerplate questionnaire):**
   - `ambiguity` (`low` | `medium` | `high`): clarity of target audience, acceptance criteria, privacy/budget bounds, and user interface.
   - `error_cost` (`low` | `high`): reversible local/branch change (`low`) versus public users, paid APIs, credentials, or external side effects (`high`).

2. **Choose the intake mode:**
   - **Fast-Track (`low` + `low`):** Ask at most 1 clarifying question, write a 5-10 line Micro-Constitution (goal, 3 invariants, verification command), and start implementing on a feature branch.
   - **Targeted Forks (`medium` or `low + high`):** Propose a concrete architecture plus 2-4 concise decision forks (recommended option first, "defer for now" last).
   - **Discovery Session (`high`):** Run a short interactive Q&A (one focused question per turn) to uncover hidden constraints and fill out [constitution.template.md](constitution.template.md).

3. **Pick the simplest runtime that fits ("it depends"):**
   - **Native Script / Skill:** pure Python stdlib CLI, `SKILL.md` workflow, or scheduled report.
   - **Edge / Local Hybrid:** Cloudflare Worker / Pages / R2 or a local daemon behind a tunnel.
   - **Standalone Product Repo:** dedicated MIT or private repo with CI, secret scanning (`gitleaks`), evals, and budget caps.

4. **Enforce Anti-Slop UI standards (when building a web UI):**
   - No generic purple-blue AI gradients, glowing blobs, or glassmorphism cards.
   - Prefer crisp typography, flat matte colors, high contrast, real terminal demos, and verifiable facts.

5. **Execute with AIWA Core guardrails:**
   - Never push directly to `main`; use feature branches and PRs.
   - Run automated tests + secret scanning + an independent critic review pass before merge.
   - Gate static-site production releases on byte-verified previews (`aiwa deploy-preview` -> `aiwa deploy-promote`).
   - Record a verified `HANDOFF.md` (`aiwa close`) at every milestone so another model or device can continue seamlessly.
