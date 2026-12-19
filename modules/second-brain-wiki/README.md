# AIWA Module: Second Brain Wiki

A zero-dependency, Git-backed personal knowledge base (`raw/`, `atoms/`, `wiki/`) with automatic backlinks, deterministic index generation, read-only linting, and fail-closed agent context slicing.

## How it works

- **`raw/`** — immutable captured sources (never exported into AI context slices).
- **`atoms/`** — atomic notes and durable memory cards (`type: memory`) with explicit `sensitivity` frontmatter.
- **`wiki/`** — synthesized evergreen pages linked via `[[wiki/slug]]` or `[[atoms/slug]]`.
- **Fail-closed `slice`:** exports only `public` or `personal` pages into a single portable Markdown file you can hand to any model (Claude, ChatGPT, Gemini, Ollama) — strictly excluding `raw/`, `confidential`, `secret`, unlabeled files, and `access:` lines.

## 60-second quick start

```bash
# 1. Initialize a new Second Brain Wiki
python3 modules/second-brain-wiki/wiki_tool.py init ~/aiwa-wiki

# 2. Rebuild backlinks and deterministic index.md
python3 modules/second-brain-wiki/wiki_tool.py build ~/aiwa-wiki

# 3. Lint links, orphans, frontmatter, and secrets (read-only)
python3 modules/second-brain-wiki/wiki_tool.py check ~/aiwa-wiki

# 4. Generate a safe agent context slice (max sensitivity: personal)
python3 modules/second-brain-wiki/wiki_tool.py slice ~/aiwa-wiki --max-sensitivity personal
```

Return to the [AIWA README](../../README.md).
