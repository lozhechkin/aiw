# AIWA — AI Workspace

AIWA stands for **Artificial Intelligence Workspace Assistant** (Айва in Russian). It helps you pick up work in your AI workspace from another chat or device. Your project files hold the decisions, tasks, and evidence an assistant needs to continue. Google Drive syncs the documents. GitHub keeps the code and its history. Earlier releases use the name AIWorkspace.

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

## What AIWA does

- Creates a workspace and English project, task, handoff, and assistant instructions.
- Links a project to a GitHub repository and clones it outside the workspace.
- Uses Drive for desktop for file sync and your existing Git credentials for GitHub.
- Checks the local layout and the format of saved repository URLs without writing.
- Optionally reads a native Google Doc, appends text with a revision guard and readback, and reports a GitHub PR head and CI checks.

Drive synchronization is managed by Google Drive for desktop. GitHub pull requests are opened in GitHub or with your authenticated GitHub CLI. See [integrations](docs/INTEGRATIONS.md) for optional native Docs and PR reporting, [scheduled reports](docs/SCHEDULED-REPORTS.md) for opt-in local status reporting and how to stop it, and [static-site deploy](docs/STATIC-DEPLOY.md) for opt-in preview-before-production static hosting gates. Richer integrations are described in the [roadmap](docs/ROADMAP.md).

A local-only pilot remains available. Choose a local root and omit `--github` and `--checkout`. Rerunning `setup` preserves existing project files. To link a local project to GitHub later, rerun `setup` with `--github`. With `--checkout`, an existing checkout must have a commit, the expected Git root, and the original origin URL. You can also run `doctor --root <workspace>` to diagnose an existing layout. Add `--hints` for suggested repairs or `--json` for a structured report containing `ok`, `messages`, `warnings`, `failures`, and `hints`. Warnings alone leave the exit code at 0; a failed diagnostic returns 1. The command reports issues without applying repairs.

## Package install and reference documentation

AIWA can be run directly with `python3 aiworkspace.py ...` or installed locally as the `aiwa` console command (`python3 -m pip install --no-deps .` from a verified checkout, or `python3 -m pip install --no-index --find-links <dist-dir> aiwa` after running `release-verify`).

- [CLI reference](docs/CLI-REFERENCE.md) · [Frozen v1 schemas](docs/SCHEMAS-V1.md) · [Signed release distribution](docs/RELEASE-DISTRIBUTION.md)
- [Portable skills bundles](docs/SKILLS-BUNDLE.md) · [Multi-host sync discovery](docs/MULTI-HOST-SYNC.md) · [Status cards](docs/STATUS-CARDS.md) · [Voice handoffs](docs/VOICE-HANDOFF.md)
- [Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md) · [Release notes](CHANGELOG.md)

Released under the [MIT License](LICENSE), covering the code, documentation, and templates in this release.
