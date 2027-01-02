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
  <code>/\\\/\//\</code> · <a href="https://aiwa.build"><strong>aiwa.build</strong></a> · <a href="https://aiwa.build/#scenarios">What You Can Build</a> · <a href="https://aiwa.build/modules/#lego">Stack Builder</a> · <a href="https://aiwa.build/modules/#roadmap">Roadmap</a> · <a href="https://aiwa.build/founder/">Founder's OS</a> · <a href="https://github.com/lozhechkin/aiw/discussions">Discussions</a>
</p>

# AIWA — Build Your Own AI Workspace. Start With One Problem Today.

**Own your AI memory. Swap any model.**

**AIWA** (*AI Workspace AIWA* — a recursive acronym in the GNU tradition, named after **quince** — *айва / Cydonia*) is a free, MIT-licensed, modular open-source toolkit for building your own personal AI workspace on top of plain **Markdown** and **Git** — with zero external dependencies in the core CLI and zero vendor lock-in.

- **Start in 2 minutes** with the problem you have today: structured cross-model handoffs (`aiwa close` → `HANDOFF.md` → `aiwa start`) across Claude, Codex, ChatGPT, Gemini, Cursor, and `$0` local Ollama.
- **Grow only as you need:** snap on independent opt-in modules for local LLM routing, AI subscription & TCO tracking, a Second Brain Wiki, mobile/voice capture, scoped GitHub MCP access, and software-factory discipline.
- **Honest separation of layers:** AIWA Core stays a single zero-dependency Python 3.9+ stdlib CLI. Everything else is optional and documented in the machine-readable [`catalog/modules.json`](catalog/modules.json).

## Works with any LLM provider (present or future)

AIWA is strictly provider-agnostic — nothing in Core is hardcoded to a single vendor:
- **Frontier & Cloud:** Claude / Claude Code, ChatGPT / Codex CLI, Gemini / Antigravity, Grok, Perplexity
- **Open-Weight, Global APIs & Gateways:** DeepSeek, Mistral, Qwen, Kimi, GLM / Z.ai, OpenRouter, AWS Bedrock, Google Vertex AI, Azure OpenAI
- **Agentic IDEs & CLIs:** Cursor, Windsurf, Cline, Roo Code, OpenCode, Aider
- **`$0` Local & Self-Hosted:** Ollama, llama.cpp, LM Studio, vLLM, MLX
- **Bring any new provider:** any assistant that reads Markdown/Git works on day one via `AGENTS.md` + `HANDOFF.md`; any OpenAI-compatible API, local server, or CLI lane plugs into `modules/llm-router/llm-pool.yaml` in ~5 lines.

## 60-second local quick start (no cloud accounts required)

Requires only **Python 3.9+** and **Git** (pure standard library — zero external Python dependencies).

```bash
# 0. Try the 10-second offline walkthrough with zero setup (auto-cleans temp files)
python3 aiworkspace.py demo

# 1. Clone pinned release & install cleanly (`pipx install .` or `python3 -m pip install --no-deps .`):
#    git clone --branch v1.3.1 --depth 1 https://github.com/lozhechkin/aiw.git && cd aiw
python3 aiworkspace.py setup ~/AIWorkspace-demo demo

# 2. End a work block in Model A (records structured TASKS.md + HANDOFF.md)
python3 aiworkspace.py close ~/AIWorkspace-demo demo \
  --result "API spec drafted and reviewed" \
  --evidence "10 Projects/demo/TASKS.md" \
  --task "Draft API spec" \
  --next-action "Implement tests in Codex, Gemini, or local Ollama"

# 3. Pick up from the exact verified state in any other model or device
python3 aiworkspace.py start ~/AIWorkspace-demo demo
python3 aiworkspace.py check ~/AIWorkspace-demo
```

> **Honest note on handoffs & evidence:** AIWA does not copy hidden vendor chat logs across providers. Instead, `aiwa close` records a concise, diffable checkpoint (`PROJECT.md`, `TASKS.md`, `HANDOFF.md`), archives the previous handoff in `90 Archive/`, and checks readback integrity. Local file paths and commit SHAs passed to `--evidence` are inspected (`evidenceCheck` in `--json`; add `--strict-evidence` to fail on unverified or missing paths).

### 5 daily commands first

`demo` · `setup` · `status` · `start` · `close` (plus `handoff-log` for history search) — the remaining commands (`doctor`, `check`, skills bundles, deploy gates, PR queues, etc.) are documented in [docs/CLI-REFERENCE.md](docs/CLI-REFERENCE.md).

## Modular Toolkit & Public Roadmap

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
- [CLI reference (53 commands)](docs/CLI-REFERENCE.md) · [Frozen v1 schemas](docs/SCHEMAS-V1.md) · [Signed release distribution](docs/RELEASE-DISTRIBUTION.md)
- [Portable skills bundles](docs/SKILLS-BUNDLE.md) · [Multi-host sync discovery](docs/MULTI-HOST-SYNC.md) · [Status cards](docs/STATUS-CARDS.md) · [Voice handoffs](docs/VOICE-HANDOFF.md)
- [Architecture](docs/ARCHITECTURE.md) · [Core v0.1–v1.0 history](docs/ROADMAP.md) · [Release notes](CHANGELOG.md)

## Community & feedback

- **Telegram community (topics):** [@aiwacommunity](https://t.me/aiwacommunity)
- **Ideas, Module Voting & Show Your Stack:** [GitHub Discussions](https://github.com/lozhechkin/aiw/discussions)
- **Feature requests & bug reports:** [Structured Issue templates](https://github.com/lozhechkin/aiw/issues/new/choose)
- **Website, interactive scenarios & stack builder:** [https://aiwa.build](https://aiwa.build) (`https://aiwa.build/llms.txt` for AI agents)

Released under the [MIT License](LICENSE), covering the code, documentation, and templates in this release.
