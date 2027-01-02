"""Autonomy A/B/C structured triage for voice transcripts (zero-dep + pluggable LLM hook)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
from typing import Any


SENTENCE_SPLIT_RE = re.compile(r"(?:\n+|(?<=[.!?])\s+)")
FILE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_@/:.-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+(?:\.[A-Za-z0-9]+)?|[A-Za-z0-9_-]+\.(?:py|md|json|ya?ml|ts|tsx|js|mjs|sh|toml|txt))\b"
)
EXPLICIT_PROJECT_RE = re.compile(
    r"(?i)(?:\b(?:project|for project|in project|repo|проект[аеу]?)\s+([a-z0-9][a-z0-9_-]{1,32})\b|\[([a-z0-9][a-z0-9_-]{1,32})\])"
)

LEVEL_C_CUES = (
    "buy domain",
    "purchase domain",
    "register domain",
    "credit card",
    "billing",
    "paid plan",
    "cancel subscription",
    "upgrade subscription",
    "oauth consent",
    "rotate production",
    "production secret",
    "delete production",
    "transfer money",
    "wire transfer",
    "оплатить",
    "купить домен",
    "отменить подписку",
    "кредитн",
    "прод-секрет",
    "удалить прод",
)

LEVEL_B_CUES = (
    "should we ",
    "decide whether",
    "option a",
    "option 1",
    "either ",
    " vs ",
    "versus ",
    "fork:",
    "trade-off",
    "tradeoff",
    "architecture choice",
    "external email",
    "announce publicly",
    "publish publicly",
    "развилка",
    "стоит ли",
    "выбрать между",
    "решить, ",
    " или ",
)

DECISION_CUES = (
    "we decided",
    "decision:",
    "let's standardize",
    "agreed to",
    "keeping ",
    "keep ",
    "решили ",
    "решение:",
    "договорились",
)

TASK_CUES = (
    "todo",
    "task:",
    "action:",
    "need to ",
    "let's ",
    "please ",
    "add ",
    "update ",
    "implement ",
    "fix ",
    "write ",
    "create ",
    "refactor ",
    "document ",
    "verify ",
    "check ",
    "remove ",
    "clean up ",
    "нужно ",
    "надо ",
    "добавь",
    "обнови",
    "исправь",
    "напиши",
    "создай",
    "проверь",
    "сделай",
)

QUESTION_CUES = (
    "?",
    "open question",
    "question:",
    "not sure if",
    "need to find out",
    "вопрос:",
    "непонятно",
)

OPTION_OR_RE = re.compile(r"(?i)(?:between|either|whether to|should we)\s+(.+?)\s+(?:or|vs\.?|versus)\s+(.+?)(?:[?.!]|$)")


def _make_voice_id(date_str: str, project: str, kind: str, title: str) -> str:
    norm = re.sub(r"\s+", " ", title.strip().lower())
    digest = hashlib.sha256(f"{project}|{kind}|{norm}".encode("utf-8")).hexdigest()[:8]
    return f"VH-{date_str.replace('-', '')}-{digest}"


def _discover_workspace_projects(workspace_root: Path | None) -> list[str]:
    if not workspace_root:
        return []
    projects_dir = workspace_root / "10 Projects"
    if not projects_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in projects_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )


def _detect_project(sentence: str, known_projects: list[str], default_project: str) -> str:
    match = EXPLICIT_PROJECT_RE.search(sentence)
    if match:
        candidate = (match.group(1) or match.group(2) or "").strip().lower()
        if candidate:
            return candidate

    lowered = sentence.lower()
    for slug in known_projects:
        if re.search(rf"\b{re.escape(slug.lower())}\b", lowered):
            return slug
    return default_project


def _extract_file_refs(sentence: str) -> list[str]:
    refs: list[str] = []
    for match in FILE_REF_RE.finditer(sentence):
        ref = match.group(1).strip(".,;:()[]{}\"'")
        if ref and not ref.startswith(("http://", "https://")) and ref not in refs:
            refs.append(ref)
    return refs


def _classify_level(sentence: str, kind: str) -> tuple[str, str, list[str]]:
    lowered = sentence.lower()
    for cue in LEVEL_CUES_MATCH(lowered, LEVEL_C_CUES):
        return (
            "C",
            f"Owner-only action ({cue}): never auto-applied to workspace.",
            [],
        )

    for cue in LEVEL_CUES_MATCH(lowered, LEVEL_B_CUES):
        options = _build_fork_options(sentence)
        return (
            "B",
            f"Owner decision fork ({cue}): requires explicit owner choice before applying.",
            options,
        )

    if kind == "question":
        return (
            "B",
            "Open question: recorded in follow-up digest rather than auto-executed.",
            ["Answer in next session", "Defer for now"],
        )

    return (
        "A",
        "Safe autonomous local workspace update (eligible for TASKS.md / HANDOFF.md).",
        [],
    )


def LEVEL_CUES_MATCH(lowered: str, cues: tuple[str, ...]) -> list[str]:
    return [cue for cue in cues if cue in lowered]


def _build_fork_options(sentence: str) -> list[str]:
    match = OPTION_OR_RE.search(sentence)
    if match:
        opt_a = match.group(1).strip(" ,;:\"'")
        opt_b = match.group(2).strip(" ,;:\"'")
        if opt_a and opt_b:
            return [
                f"{opt_a} (Recommended — review trade-offs)",
                opt_b,
                "Defer for now",
            ]
    return [
        "Proceed with simplest minimal option (Recommended)",
        "Explore alternative architecture first",
        "Defer for now",
    ]


def _clean_title(sentence: str) -> str:
    title = re.sub(r"^(?:task|todo|action|decision|fork|question|решение|вопрос|развилка)\s*:\s*", "", sentence.strip(), flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title).strip()
    if len(title) > 140:
        title = title[:137].rstrip() + "..."
    return title


def _run_llm_hook(text: str, llm_cmd: str, timeout_sec: int = 120) -> list[dict[str, Any]]:
    argv = shlex.split(llm_cmd)
    if not argv:
        raise ValueError("Empty --llm-cmd")
    proc = subprocess.run(
        argv,
        input=text,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Pluggable LLM hook failed (rc={proc.returncode}): {err[:300]}")
    payload = json.loads(proc.stdout)
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError("LLM hook must return a JSON list or {\"items\": [...]}")
    return items


def triage_transcript(
    text: str,
    *,
    default_project: str = "demo",
    workspace_root: Path | None = None,
    date_str: str | None = None,
    llm_cmd: str | None = None,
) -> dict[str, Any]:
    """Extract decisions, tasks, and open questions classified into Autonomy A / B / C."""
    run_date = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    known_projects = _discover_workspace_projects(workspace_root)

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if llm_cmd:
        raw_items = _run_llm_hook(text, llm_cmd)
        for raw in raw_items:
            kind = str(raw.get("kind", "task")).lower()
            if kind not in {"task", "decision", "question"}:
                kind = "task"
            title = _clean_title(str(raw.get("title", "")))
            if not title:
                continue
            project = str(raw.get("project") or default_project).strip() or default_project
            level = str(raw.get("autonomy_level") or "B").upper()
            if level not in {"A", "B", "C"}:
                level = "B"
            refs = [str(r) for r in raw.get("file_refs", []) if isinstance(r, str)]
            options = [str(o) for o in raw.get("options", []) if isinstance(o, str)]
            vid = str(raw.get("voice_id") or _make_voice_id(run_date, project, kind, title))
            if vid in seen_ids:
                continue
            seen_ids.add(vid)
            items.append(
                {
                    "voice_id": vid,
                    "kind": kind,
                    "autonomy_level": level,
                    "autonomy_reason": str(raw.get("autonomy_reason", "Extracted via pluggable LLM hook.")),
                    "project": project,
                    "title": title,
                    "raw_excerpt": str(raw.get("raw_excerpt", title)),
                    "file_refs": refs,
                    "options": options,
                }
            )
    else:
        for raw_sentence in SENTENCE_SPLIT_RE.split(text.strip()):
            sentence = raw_sentence.strip(" -*\t\r\n")
            if len(sentence) < 8:
                continue
            lowered = sentence.lower()

            is_level_c = any(c in lowered for c in LEVEL_C_CUES)
            is_level_b = any(c in lowered for c in LEVEL_B_CUES)
            is_decision = any(c in lowered for c in DECISION_CUES)
            is_question = "?" in sentence or any(c in lowered for c in QUESTION_CUES)
            is_task = any(c in lowered for c in TASK_CUES)

            if is_level_c:
                kind = "task"
            elif is_level_b:
                kind = "decision"
            elif is_decision:
                kind = "decision"
            elif is_task:
                kind = "task"
            elif is_question:
                kind = "question"
            else:
                continue

            project = _detect_project(sentence, known_projects, default_project)
            level, reason, options = _classify_level(sentence, kind)
            title = _clean_title(sentence)
            vid = _make_voice_id(run_date, project, kind, title)
            if vid in seen_ids:
                continue
            seen_ids.add(vid)

            items.append(
                {
                    "voice_id": vid,
                    "kind": kind,
                    "autonomy_level": level,
                    "autonomy_reason": reason,
                    "project": project,
                    "title": title,
                    "raw_excerpt": sentence,
                    "file_refs": _extract_file_refs(sentence),
                    "options": options,
                }
            )

    counts = {
        "total": len(items),
        "level_a": sum(1 for i in items if i["autonomy_level"] == "A"),
        "level_b": sum(1 for i in items if i["autonomy_level"] == "B"),
        "level_c": sum(1 for i in items if i["autonomy_level"] == "C"),
        "tasks": sum(1 for i in items if i["kind"] == "task"),
        "decisions": sum(1 for i in items if i["kind"] == "decision"),
        "questions": sum(1 for i in items if i["kind"] == "question"),
    }
    return {
        "schema": "aiwa-vta-triage-v1",
        "date": run_date,
        "extractor": "llm-hook" if llm_cmd else "heuristic-stdlib",
        "counts": counts,
        "items": items,
    }
