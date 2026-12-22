# AIWA Module: Second Brain Wiki

A zero-dependency, Git-backed personal knowledge base (`raw/`, `atoms/`, `wiki/`) with automatic backlinks, deterministic index generation, read-only linting, and fail-closed agent context slicing.

## How it works

- **`raw/`** — immutable captured sources (never exported into AI context slices).
- **`atoms/`** — atomic notes and durable memory cards (`type: memory`) with explicit `sensitivity` frontmatter.
- **`wiki/`** — synthesized evergreen pages linked via `[[wiki/slug]]` or `[[atoms/slug]]`.
- **Fail-closed `slice`:** exports only `public` or `personal` pages into a single portable Markdown file you can hand to any model (Claude, ChatGPT, Gemini, Ollama) — strictly excluding `raw/`, `confidential`, `secret`, unlabeled files, and `access:` lines.

## Prerequisites

- Python 3.9+ standard library only (zero external dependencies, zero network calls).

## Security boundaries

- `raw/` captures are never included in `slice` output.
- `slice` is fail-closed: only pages with explicit `sensitivity: public` or `sensitivity: personal` pass; `confidential`, `secret`, unlabeled files, and `access:` lines are excluded.
- `check` runs read-only and scans for broken wikilinks, orphan pages, missing sensitivity tags, and common secret patterns.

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

## Try the bundled synthetic example

```bash
cp -r modules/second-brain-wiki/examples/sample-wiki /tmp/aiwa-sample-wiki
python3 modules/second-brain-wiki/wiki_tool.py build /tmp/aiwa-sample-wiki
python3 modules/second-brain-wiki/wiki_tool.py check /tmp/aiwa-sample-wiki
python3 modules/second-brain-wiki/wiki_tool.py slice /tmp/aiwa-sample-wiki --max-sensitivity personal
```

## Upgrade & clean removal

- **Upgrade:** `git pull` inside your `aiw` clone; existing `raw/`, `atoms/`, and `wiki/` Markdown files stay untouched.
- **Remove:** Delete your local wiki directory if no longer needed (or stop invoking `wiki_tool.py`). AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working untouched.

Return to the [AIWA README](../../README.md).
