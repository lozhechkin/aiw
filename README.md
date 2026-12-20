<p align="center">
  <a href="https://aiwa.build">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://aiwa.build/assets/aiwa-quince-lockup-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://aiwa.build/assets/aiwa-quince-lockup.svg">
      <img alt="AIWA — Open AI Workspace (/\\\/\//\)" src="https://aiwa.build/assets/aiwa-quince-lockup.svg" width="460">
    </picture>
  </a>
</p>

<p align="center">
  <code>/\\\/\//\</code> · <a href="https://aiwa.build"><strong>aiwa.build</strong></a> · <a href="https://aiwa.build/#demos">Video Demos</a> · <a href="https://aiwa.build/#lego">Lego Builder</a> · <a href="https://github.com/lozhechkin/aiw/discussions">Discussions</a> · <a href="https://github.com/lozhechkin/aiw/issues/new/choose">Feature Requests</a>
</p>

# AIWA — Own Your AI Memory. Swap Any Model.

**AIWA** (*Artificial Intelligence Workspace Assistant*, named after **quince** — *айва / Cydonia*) is a free, MIT-licensed, zero-dependency workspace CLI and modular DIY toolkit for people who work with AI every day and refuse to lock their memory inside one vendor's chat window.

Store your project briefs, decisions, tasks, skills, and verified handoffs in plain **Markdown** and **Git** on your own disk or cloud drive. Plug in **any LLM or coding agent** — Claude / Claude Code, ChatGPT / Codex CLI, Gemini / Antigravity, DeepSeek, Mistral, Grok, Qwen, Kimi, GLM / Z.ai, Perplexity, Cursor, Windsurf, Cline, Roo Code, OpenCode, Aider, OpenRouter, AWS Bedrock, Vertex AI, Azure OpenAI, or `$0` local Ollama / llama.cpp / LM Studio / vLLM / MLX — and wire up **any future provider** via `AGENTS.md` or 5 lines of YAML in `modules/llm-router/llm-pool.yaml` with zero core code changes.

## Works with any LLM provider (present or future)

AIWA is strictly provider-agnostic: nothing in the core CLI is hardcoded to a single vendor.
- **Frontier & Cloud:** Claude / Claude Code, ChatGPT / Codex CLI, Gemini / Antigravity, Grok, Perplexity
- **Open-Weight, Global APIs & Gateways:** DeepSeek, Mistral, Qwen, Kimi, GLM / Z.ai, OpenRouter, AWS Bedrock, Google Vertex AI, Azure OpenAI
- **Agentic IDEs & CLIs:** Cursor, Windsurf, Cline, Roo Code, OpenCode, Aider
- **`$0` Local & Self-Hosted:** Ollama, llama.cpp, LM Studio, vLLM, MLX
- **Bring any new provider:** any assistant that reads Markdown/Git works out of the box via `AGENTS.md`; any OpenAI-compatible API, local server, or CLI lane plugs into `modules/llm-router/llm-pool.yaml` in ~5 lines without touching core code.

## 60-second local quick start (no cloud accounts required)

Requires only **Python 3.9+** and **Git** (pure standard library — zero external Python dependencies).

```bash
# 1. Run directly from a clone (or install the `aiwa` console script with: python3 -m pip install --no-deps .)
python3 aiworkspace.py setup ~/AIWorkspace-demo demo

# 2. Record a verified handoff from your first AI session (or terminal)
python3 aiworkspace.py close ~/AIWorkspace-demo demo \
  --task "Draft launch checklist" \
  --task-owner "me" \
  --task-status "Done" \
  --result "Checklist drafted and reviewed" \
  --evidence "10 Projects/demo/TASKS.md" \
  --next-action "Open a second model and verify the checklist"

# 3. Pick up from the exact same state in any other chat, model, or device
python3 aiworkspace.py start ~/AIWorkspace-demo demo
python3 aiworkspace.py check ~/AIWorkspace-demo
```

## Why AIWA

1. **Anti-Lock-in by design:** Your memory lives in plain Markdown and your own Git repositories. If a provider bans your account, cuts quotas, or falls behind, you open the same folder in another client and keep moving.
2. **Models as swappable engines:** Start a task in one assistant, finish with `aiwa-close` (or `aiwa close`), and resume from the exact verified state in another assistant with `aiwa-start`.
3. **FinOps & local-first routing:** Classify projects by data sensitivity (`public`, `personal`, `confidential`, `secret`) and route routine or sensitive work to `$0` local models while saving frontier models for hard reasoning and review.
4. **Multi-device continuity:** Sync documents via Google Drive, Syncthing, iCloud, Dropbox, or Git/Obsidian while keeping Git checkouts isolated outside synced folders (`discover-sync`, phone-friendly `status-card`, voice handoffs).
5. **Opt-in autonomy:** Start with a local CLI and zero servers. Add event-driven or scheduled modules (Telegram inbox worker, scoped GitHub MCP proxy, scheduled status reports) only when you need them.
6. **Software factory discipline:** Turn ad-hoc AI prompting into repeatable branch → PR → test → review → preview-before-production workflows (`deploy-preview`, `deploy-promote`).
7. **Auditability and guardrails:** Read-only validation by default (`check`, `doctor --hints`), `--dry-run` previews, SHA-256 build/bundle verification, revision guards for Docs, and secret scanning.
8. **True MIT Open Source (DIY / Lego):** Zero telemetry, zero vendor lock-in, zero mandatory cloud backend. Take just the core CLI or snap on only the modules you want.

## Modular DIY architecture ("Lego" modules)

AIWA Core (`aiwa` CLI) ships everything needed for portable workspaces, tasks, handoffs, portable `SKILL.md` bundles, static-site deploy gates, and signed releases. Optional capabilities live as standalone modules in [`modules/`](modules/README.md) so you can adopt them piece by piece:

- **Core CLI (`aiwa`):** 49 read-only and guarded commands in pure Python 3.9+ stdlib ([CLI reference](docs/CLI-REFERENCE.md)).
- **Optional modules ([`modules/README.md`](modules/README.md)):**
  - `llm-router` — dynamic multi-provider + `$0` local Ollama routing with quota fuses and sensitivity gates
  - `finops-registry` — auditable pricing/limit registry validator and TCO templates
  - `second-brain-wiki` — personal Markdown knowledge base (`raw/`, `atoms/`, `wiki/`) and safe agent context slicing
  - `telegram-inbox-worker` — Cloudflare Worker for text & voice capture into `00 Inbox`
  - `github-mcp-proxy` — OAuth 2.1 + PKCE scoped branch/PR MCP proxy for GitHub
  - `sync-and-factory` — multi-host sync recipes (Drive, Syncthing, iCloud, Obsidian + Working Copy) and portable software-factory skills

## Quick start with Drive and GitHub

Clone this repository and run the commands from its root. You need Python 3.9+, Git, a locally accessible folder managed by Google Drive for desktop, and access to a GitHub repository. Use a repository with an initial commit, such as a test repository initialized with a README.

Replace the three example values before running these commands. The workspace folder and the clone destination should be new, with existing parent directories. Choose a clone destination outside all synced folders.

```bash
workspace="$HOME/path/to/synced-drive/AIWorkspace"
repository="https://github.com/your-account/demo"
checkout="$HOME/Projects/demo"

mkdir -p "$HOME/Projects"
python3 aiworkspace.py doctor --workspace-parent "$(dirname "$workspace")" --require-git
python3 aiworkspace.py setup "$workspace" demo --github "$repository" --checkout "$checkout"
python3 aiworkspace.py check "$workspace"
```

Open the workspace in Drive to verify synchronization. Then follow the [Drive and GitHub walkthrough](docs/QUICKSTART.md) to create a test change and continue it in a second chat.

For a clean installation on a new computer, account, or assistant, use the [external acceptance checklist](docs/EXTERNAL-ACCEPTANCE.md).

## Working in a chat

Give your assistant the workspace's `AGENTS.md` and your project folder. Use `aiwa-start` to pick up the last task or `aiwa-close` to verify the result and save a handoff. In Russian, you can say «Айва, закрыть» or type `айва-закрыть`. The earlier `aiw-close` spelling works in the same instructions. If you already have a workspace, you can add the [session commands](templates/AGENTS.md#session-commands) to your existing `AGENTS.md`. For client-specific setup (`CLAUDE.md`, full-path prompts, read-only connectors, multi-project selection, and local checkout lookup), see [assistants and connectors](docs/ASSISTANTS.md).

## What AIWA Core does

- Creates a portable workspace with structured project briefs, tasks, handoffs, and assistant rules (`AGENTS.md`, optional `CLAUDE.md`).
- Links projects to GitHub repositories and clones them strictly outside synced folders.
- Diagnoses layout, sync roots, checkouts, and deployment state without mutating files (`doctor --json --hints`, `check`, `discover-sync`).
- Packages, checksum-verifies, installs, and mirrors portable `SKILL.md` bundles across assistants (`skills-bundle`, `skills-install`, `skills-verify`, `skills-mirror`).
- Gates static-site production switches on byte-verified preview digests (`deploy-preview`, `deploy-promote`, `deploy-status`).
- Optionally reads/appends native Google Docs with revision guards and inspects cross-repository GitHub PR queues and inter-assistant handoff receipts.

See [integrations](docs/INTEGRATIONS.md) for optional native Docs and PR reporting, [scheduled reports](docs/SCHEDULED-REPORTS.md) for opt-in local status reporting and how to stop it, and [static-site deploy](docs/STATIC-DEPLOY.md) for opt-in preview-before-production static hosting gates.

A local-only pilot remains available. Choose a local root and omit `--github` and `--checkout`. Rerunning `setup` preserves existing project files. To link a local project to GitHub later, rerun `setup` with `--github`. With `--checkout`, an existing checkout must have a commit, the expected Git root, and the original origin URL. Warnings alone in `doctor` leave the exit code at 0; a failed diagnostic returns 1.

## Package install and reference documentation

AIWA can be run directly with `python3 aiworkspace.py ...` or installed locally as the `aiwa` console command (`python3 -m pip install --no-deps .` from a verified checkout, or `python3 -m pip install --no-index --find-links <dist-dir> aiwa` after running `release-verify`).

- [Modules catalog](modules/README.md) · [CLI reference](docs/CLI-REFERENCE.md) · [Frozen v1 schemas](docs/SCHEMAS-V1.md) · [Signed release distribution](docs/RELEASE-DISTRIBUTION.md)
- [Portable skills bundles](docs/SKILLS-BUNDLE.md) · [Multi-host sync discovery](docs/MULTI-HOST-SYNC.md) · [Status cards](docs/STATUS-CARDS.md) · [Voice handoffs](docs/VOICE-HANDOFF.md)
- [Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md) · [Release notes](CHANGELOG.md)

## Community & feedback

- **Ideas, Q&A & Show Your Stack:** [GitHub Discussions](https://github.com/lozhechkin/aiw/discussions)
- **Feature requests & bug reports:** [Structured Issue templates](https://github.com/lozhechkin/aiw/issues/new/choose)
- **Website, trailer & interactive Lego builder:** [https://aiwa.build](https://aiwa.build) ([Community & feedback](https://aiwa.build/#community))

Released under the [MIT License](LICENSE), covering the code, documentation, and templates in this release.
