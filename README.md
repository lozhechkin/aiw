<p align="center">
  <a href="https://aiwa.build">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://aiwa.build/assets/aiwa-quince-lockup-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://aiwa.build/assets/aiwa-quince-lockup.svg">
      <img alt="AIWA — Open-Source AI Workspace (/\\\/\//\)" src="https://aiwa.build/assets/aiwa-quince-lockup.svg" width="460">
    </picture>
  </a>
</p>

<p align="center">
  <code>/\\\/\//\</code> · <a href="https://aiwa.build"><strong>aiwa.build</strong></a> · <a href="https://aiwa.build/#scenarios">What You Can Build</a> · <a href="https://aiwa.build/modules/">Stack Builder</a> · <a href="https://aiwa.build/modules/#roadmap">Roadmap</a> · <a href="https://aiwa.build/founder/">Founder's OS</a> · <a href="https://github.com/lozhechkin/aiw/discussions">Discussions</a>
</p>

# AIWA — Own Your AI Memory. Swap Any Model.

When you hit a quota cap in Claude, hand code to Codex, or drop to local Ollama, you shouldn't lose your project's tasks, constraints, and verified progress. **AIWA** (*AI Workspace AIWA* — MIT, zero-dependency Python 3.9+ stdlib) stores canonical project state in plain **Markdown + Git** (`PROJECT.md`, `TASKS.md`, `HANDOFF.md`) and gives any coding agent a verified handoff CLI.

## 60-second local quick start (zero install, zero cloud accounts)

Requires only **Python 3.9+** and **Git**. Run this in any empty local folder (strictly outside cloud-synced folders):

```bash
git clone --branch v1.5.7 --depth 1 https://github.com/lozhechkin/aiw.git aiwa-demo && \
  cd aiwa-demo && \
  python3 aiworkspace.py demo --scenario billing
```

What happens (deterministic offline walkthrough using real Git + 3 `unittest` tests — no LLM API call required):

```text
AIWA Real-Bug Billing Demo (Git repo + 3 real unittest tests: 119 USD -> 20 USD)

1. [adopt] Adopted local Git repo 'ledger' (3 tasks, 3 real unit tests)
2. [reproduce] Initial test run failed as expected (exit=1: 119 USD != 20 USD)
3. [close-model-a] Saved ARCH-02 decision + HANDOFF.md in Model A
4. [start-model-b] Model B restored goal, ARCH-02 constraint & failing task
5. [verify-close] Applied 4-line fix to cost.py, passed 3/3 tests via --verify-cmd --strict-evidence

Final verified state (aiwa start):
   | Last verified result: Fixed duplicate invoice handling in cost.py; 3/3 tests passed
   | Evidence: cost.py [checked: file exists] | [verified: cmd exit=0 head=... sha256=...]
   | Active constraint: ... ARCH-02: Keep first occurrence on duplicate invoice IDs. Preserve original tests.
   | Tasks: open=1 in_progress=0 in_review=0 done=2
```

Add `--keep ./billing-sandbox` to inspect the generated repo, workspace, `HANDOFF.md`, and archive yourself.

## Adopt your own Git repo (non-destructive)

Inside the cloned `aiwa-demo` folder (or after `pipx install .` / `pip install --no-deps .` in a venv):

```bash
# 1. Create a workspace and first project (or adopt an existing repo without touching its files:
#    python3 aiworkspace.py adopt ~/Projects/your-repo --workspace ~/AIWorkspace --dry-run)
python3 aiworkspace.py setup ~/AIWorkspace-demo demo

# 2. End a work block in Model A (records structured TASKS.md + HANDOFF.md + archives prior handoff)
python3 aiworkspace.py close ~/AIWorkspace-demo demo \
  --result "API spec drafted and reviewed" \
  --evidence "10 Projects/demo/TASKS.md" \
  --task "Draft API spec" \
  --next-action "Implement tests in Codex, Gemini, or local Ollama"

# 3. Pick up from the exact verified state in any other model or device
python3 aiworkspace.py start ~/AIWorkspace-demo demo
python3 aiworkspace.py check ~/AIWorkspace-demo
```

### 5 daily commands first

`demo` · `setup` · `status` · `start` · `close` (plus `adopt`, `handoff-log`, `checkout-rebind`, and `upgrade --dedupe-tasks`) — the remaining operational commands are documented in [docs/CLI-REFERENCE.md](docs/CLI-REFERENCE.md).

## Why not just `AGENTS.md` + Git?

You can start with plain `AGENTS.md` + Markdown files — AIWA Core is built directly on that convention (so if you stop using the CLI, your files stay 100% readable). The CLI earns its keep once multiple sessions and agents touch real projects:

- **Structured session handoffs & searchable history:** `aiwa close` archives prior `HANDOFF.md` snapshots into `90 Archive/`, updates `TASKS.md`, checks readback, and makes past decisions searchable via `aiwa handoff-log`.
- **Advisory write locking:** serializes concurrent `close` / `task-add` writers on the same machine so parallel agents don't clobber `TASKS.md` or lose handoffs.
- **Repository identity & staleness guards:** binds Git history (`repoRootCommits` with `shallow -> unshallow` continuity and `checkout-rebind`), warns across `start` / `status-card` / `status-index` when code changes or a checkout disappears after verification, and fails closed if a bound checkout is missing or swapped.
- **Crash-safe upgrades & recovery:** `aiwa upgrade` validates Markdown task tables, migrates legacy project metadata, repairs broken tables/duplicates (`--dedupe-tasks`) with archive backups, and preserves user files.

## Honest guarantees & boundaries

- **What AIWA checks mechanically:** file/commit existence (`evidenceCheck`), `--verify-cmd` exit code + stdout/stderr SHA-256 + TOCTOU guard (invalidating verification if `HEAD` or tracked source files mutate while `--verify-cmd` is running), repository identity, and workspace layout (`aiwa check`).
- **What AIWA does NOT prove:** an exit-0 command cannot verify arbitrary prose claims written in `--result`, and AIWA does not copy hidden vendor chat histories across providers. Manual web-chat pastes bypass `modules/llm-router` — review sensitive text first.

## Works with any LLM provider (present or future)

AIWA Core has zero vendor lock-in — any assistant that reads Markdown/Git works on day one:

- **Frontier & Cloud:** Claude / Claude Code, ChatGPT / Codex CLI, Gemini / Antigravity, Grok, Perplexity
- **Open-Weight, Global APIs & Gateways:** DeepSeek, Mistral, Qwen, Kimi, GLM / Z.ai, OpenRouter, AWS Bedrock, Google Vertex AI, Azure OpenAI
- **Agentic IDEs & CLIs:** Cursor, Windsurf, Cline, Roo Code, OpenCode, Aider
- **`$0` Local & Self-Hosted:** Ollama, llama.cpp, LM Studio, vLLM, MLX

## Optional Modular Toolkit & Public Roadmap

You can use **AIWA Core** forever without touching a single optional module. When you want more, snap on independent opt-in modules from `modules/`:

| Horizon | Components | Details |
| --- | --- | --- |
| **Available today** | **AIWA Core** + 16 DIY modules (`llm-router`, `finops-registry`, `AI Subscription Manager` (Beta), `second-brain-wiki`, `vault-and-secrets-guard` (Beta), `personal-chief-of-staff` (Beta), `voice-to-action` (Beta), `telegram-inbox-worker` (Beta), `github-mcp-proxy` (Beta), `sync-and-factory`, `integration-hub` (Beta), `dynamic-workflows` (Beta), `mobile-companion` (Beta), `corp-edition` (Beta), `session-hub` (Beta), `gws-bridge` (Beta)) + [`aiwa eval`](docs/EVAL.md) (Beta) | [Modules catalog](modules/README.md) · [`catalog/modules.json`](catalog/modules.json) |
| **Coming next** | *Wave 1 shipped as v1 Beta!* Next wave is open for community voting in [Discussions #105](https://github.com/lozhechkin/aiw/discussions/105) | [Extraction backlog](docs/ROADMAP-MODULES.md) |
| **On the horizon** | **Multi-Agent Orchestrator**, **Autonomous Product Owner**, **Mission Control (Local Panel)** *(running in founder's workspace)* | [Extraction backlog](docs/ROADMAP-MODULES.md) · [Founder's OS walkthrough](https://aiwa.build/founder/) |

## Quick start with Drive and GitHub

Clone this repository and run the commands from its root. You need Python 3.9+, Git, a locally accessible synced folder (Google Drive, Syncthing, iCloud, or Dropbox), and access to a GitHub repository. Keep Git checkouts strictly outside all synced folders.

```bash
workspace="$HOME/path/to/synced-drive/AIWorkspace"
repository="https://github.com/your-account/demo"
checkout="$HOME/Projects/demo"

mkdir -p "$HOME/Projects"
python3 aiworkspace.py doctor --workspace-parent "$(dirname "$workspace")" --require-git
python3 aiworkspace.py setup "$workspace" demo --github "$repository" --checkout "$checkout"
python3 aiworkspace.py check "$workspace"
```

Then follow the [Drive and GitHub walkthrough](docs/QUICKSTART.md) or the [external acceptance checklist](docs/EXTERNAL-ACCEPTANCE.md).

## Working in a chat

Point any AI assistant at your workspace's `AGENTS.md` and project folder. Use `aiwa-start` to load the verified state or `aiwa-close` to check evidence and save a structured handoff (in Russian: «Айва, старт» / «Айва, закрыть»). See [assistants and connectors](docs/ASSISTANTS.md) for client-specific setup (`CLAUDE.md`, connectors, multi-project selection).

## What AIWA Core does

- Creates a portable workspace with structured project briefs, tasks, handoffs, and assistant rules (`AGENTS.md`, optional `CLAUDE.md`).
- Links projects to GitHub repositories and clones them strictly outside synced folders.
- Diagnoses layout, sync roots, checkouts, and deployment state read-only (`doctor --json --hints`, `check`, `discover-sync`).
- Packages, checksum-verifies, installs, and mirrors portable `SKILL.md` bundles across assistants (`skills-bundle`, `skills-install`, `skills-verify`, `skills-mirror`).
- Gates static-site production switches on byte-verified preview digests (`deploy-preview`, `deploy-promote`, `deploy-status`).
- Records durable voice handoffs (`voice-handoff`, `voice-lookup`), phone-friendly status cards (`status-card`, `status-index`), and read-only cross-repo PR queues (`pr-queue`, `inbox-*`).

## Package install and reference documentation

Run directly via `python3 aiworkspace.py ...` (zero-install launcher shim), or install the `aiwa` CLI cleanly via `pipx install .` / `python3 -m pip install --no-deps .` (all internal modules now live inside the `aiwa` package — zero flat top-level module pollution in `site-packages`). Verify GitHub Release tarball checksums with `sha256sum -c SHA256SUMS.txt` (or build/verify OpenSSH-signed manifests with `aiwa release-manifest` and `aiwa release-verify`). Note: AIWA Core CLI has zero third-party dependencies; optional Cloudflare Worker modules require Node.js/npm and encrypted vault operations require the `age` binary.

- [Modules catalog](modules/README.md) · [Machine-readable catalog](catalog/modules.json) · [Module extraction roadmap](docs/ROADMAP-MODULES.md)
- [CLI reference](docs/CLI-REFERENCE.md) · [Frozen v1 schemas](docs/SCHEMAS-V1.md) · [Signed release distribution](docs/RELEASE-DISTRIBUTION.md)
- [Portable skills bundles](docs/SKILLS-BUNDLE.md) · [Multi-host sync discovery](docs/MULTI-HOST-SYNC.md) · [Status cards](docs/STATUS-CARDS.md) · [Voice handoffs](docs/VOICE-HANDOFF.md)
- [Architecture](docs/ARCHITECTURE.md) · [Core v0.1–v1.0 history](docs/ROADMAP.md) · [Release notes](CHANGELOG.md)

## Community & feedback

- **Telegram community (topics):** [@aiwacommunity](https://t.me/aiwacommunity)
- **Ideas, Module Voting & Show Your Stack:** [GitHub Discussions](https://github.com/lozhechkin/aiw/discussions)
- **Feature requests & bug reports:** [Structured Issue templates](https://github.com/lozhechkin/aiw/issues/new/choose)
- **Website, interactive scenarios & stack builder:** [https://aiwa.build](https://aiwa.build) (`https://aiwa.build/llms.txt` for AI agents)

Released under the [MIT License](LICENSE), covering the code, documentation, and templates in this release.
