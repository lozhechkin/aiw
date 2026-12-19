# Multi-Host Sync Recipes

AIWA keeps your workspace documents (`00 Inbox/`, `10 Projects/`, `20 Library/`, `30 Templates/`, `90 Archive/`, `99 System/`, `AGENTS.md`) portable across devices and sync backends. **One non-negotiable rule applies to every recipe:** never place `.git` repositories or `AIWORKSPACE_STATE_HOME` inside a cloud-synced folder.

See also [docs/MULTI-HOST-SYNC.md](../../docs/MULTI-HOST-SYNC.md).

---

## Recipe 1: Google Drive for Desktop (reference setup)

Best when you also use cloud AI chats (Claude, ChatGPT, Gemini) with Drive/Docs connectors.

1. Install Google Drive for desktop and pick a new child folder under `My Drive` (for example `My Drive/AIWorkspace`).
2. Mark the workspace folder **Available offline** so local CLI assistants can read it without streaming latency.
3. Keep all Git clones in a separate local directory (e.g. `~/Projects/<slug>`):
   ```bash
   python3 aiworkspace.py setup "$HOME/Google Drive/My Drive/AIWorkspace" demo \
     --github https://github.com/your-account/demo \
     --checkout "$HOME/Projects/demo"
   ```

---

## Recipe 2: Syncthing (100% self-hosted, peer-to-peer, zero cloud)

Best for maximum privacy across macOS, Linux, and Android/iOS without third-party cloud storage.

1. Create a synced folder `~/Sync/AIWorkspace` in Syncthing across your devices.
2. Add an `.stignore` rule excluding any accidental temporary files (`*.tmp`, `.DS_Store`, `.git`).
3. Verify discovery and layout on each host:
   ```bash
   python3 aiworkspace.py doctor \
     --root "$HOME/Sync/AIWorkspace" \
     --sync-search-root "$HOME/Sync" \
     --sync-provider syncthing \
     --require-git \
     --hints
   ```
4. On each machine, clone linked Git repositories into a non-synced folder (`~/Projects/`) and register them locally with `aiwa setup --github ... --checkout ...`.

---

## Recipe 3: iCloud Drive (Apple ecosystem)

1. Create `~/Library/Mobile Documents/com~apple~CloudDocs/AIWorkspace`.
2. Right-click the folder in Finder and select **Keep Downloaded** so files remain accessible offline.
3. Keep Git checkouts outside iCloud (`~/Projects/<slug>`).
4. Use `aiwa status-card` / `aiwa status-index` to generate lightweight Markdown summaries readable directly in the iOS Files app.

---

## Recipe 4: Obsidian + Working Copy (iOS + Desktop Git-native)

Best if you prefer editing project notes and your Second Brain Wiki inside Obsidian on macOS/Linux and iPhone/iPad.

1. Open your AIWA workspace folder (or your `second-brain-wiki` repository) as an **Obsidian Vault**.
2. On iOS, clone the Git-backed wiki or workspace notes repository in **Working Copy**, enable **Sync Directory** to the Obsidian vault folder, and commit/push changes from iPhone.
3. Keep code repositories separate from your notes vault so heavy builds (`node_modules/`, `.venv/`) never sync to mobile.
4. Before switching models or devices, run `aiwa close` (or ask your assistant to run `aiwa-close`) so `TASKS.md` and `HANDOFF.md` record the exact commit SHA and next action.

Return to [Sync & Factory README](README.md).
