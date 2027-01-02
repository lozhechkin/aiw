#!/usr/bin/env python3
"""AIWA Voice to Action (v1 Beta) CLI.

Zero-dependency Python 3.9+ stdlib pipeline turning voice notes or raw transcripts
into immutable 0600 ledgers, A/B/C triaged items, read-only workspace fact-checks,
idempotent TASKS.md / HANDOFF.md updates, and closed-loop follow-up digests.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from vta.factcheck import factcheck_items
from vta.ledger import ingest_transcript, read_ledger, run_stt_hook
from vta.triage import triage_transcript
from vta.writer import apply_to_workspace, render_digest


def _load_text_source(args: argparse.Namespace) -> tuple[str, str]:
    if getattr(args, "audio", None):
        if not getattr(args, "stt_cmd", None):
            raise SystemExit("--audio requires --stt-cmd (e.g. 'whisper-cli --no-timestamps')")
        return run_stt_hook(Path(args.audio), args.stt_cmd), "audio-stt"
    if getattr(args, "input_file", None):
        path = Path(args.input_file)
        if not path.is_file():
            raise SystemExit(f"Input transcript file not found: {path}")
        return path.read_text(encoding="utf-8"), "file"
    if getattr(args, "text", None):
        return str(args.text), "inline-text"
    raise SystemExit("Provide one of --text, --input-file, or --audio (+ --stt-cmd)")


def cmd_ingest(args: argparse.Namespace) -> int:
    raw_text, source = _load_text_source(args)
    entry = ingest_transcript(
        Path(args.ledger_dir),
        raw_text,
        source=args.source or source,
        session_id=args.session_id,
    )
    if args.format == "json":
        print(json.dumps(entry, indent=2, ensure_ascii=False))
    else:
        print(f"Ingested session {entry['session_id']} ({entry['char_count']} chars, sha256={entry['sha256'][:16]}...)")
        if entry["redacted_secret_kinds"]:
            print(f"Secret scrubbing applied: {', '.join(entry['redacted_secret_kinds'])}")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    if args.ledger_dir:
        entries = read_ledger(Path(args.ledger_dir))
        if not entries:
            raise SystemExit("Ledger contains no transcript entries")
        text = entries[-1]["text"]
    elif args.input_file:
        text = Path(args.input_file).read_text(encoding="utf-8")
    else:
        raise SystemExit("Provide --ledger-dir or --input-file")

    ws = Path(args.workspace) if args.workspace else None
    result = triage_transcript(
        text,
        default_project=args.default_project,
        workspace_root=ws,
        llm_cmd=args.llm_cmd,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_factcheck(args: argparse.Namespace) -> int:
    triage_data = json.loads(Path(args.triage_json).read_text(encoding="utf-8"))
    result = factcheck_items(
        triage_data,
        workspace_root=Path(args.workspace),
        repo_root=Path(args.repo_root) if args.repo_root else None,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    entries = read_ledger(Path(args.ledger_dir))
    if not entries:
        raise SystemExit("Ledger contains no transcript entries")
    latest = entries[-1]
    ws = Path(args.workspace)
    repo = Path(args.repo_root) if args.repo_root else None

    triaged = triage_transcript(
        latest["text"],
        default_project=args.default_project,
        workspace_root=ws,
        date_str=str(latest.get("recorded_at", ""))[:10] or None,
        llm_cmd=args.llm_cmd,
    )
    checked = factcheck_items(triaged, workspace_root=ws, repo_root=repo)
    digest = apply_to_workspace(
        checked,
        workspace_root=ws,
        session_id=str(latest["session_id"]),
        session_sha256=str(latest.get("sha256", "")),
        redacted_secret_kinds=list(latest.get("redacted_secret_kinds", [])),
        apply=bool(args.apply),
    )
    print(render_digest(digest, fmt=args.format))
    return 0


def cmd_pipeline(args: argparse.Namespace) -> int:
    raw_text, source = _load_text_source(args)
    entry = ingest_transcript(
        Path(args.ledger_dir),
        raw_text,
        source=args.source or source,
        session_id=args.session_id,
    )
    ws = Path(args.workspace)
    repo = Path(args.repo_root) if args.repo_root else None

    triaged = triage_transcript(
        entry["text"],
        default_project=args.default_project,
        workspace_root=ws,
        date_str=str(entry.get("recorded_at", ""))[:10] or None,
        llm_cmd=args.llm_cmd,
    )
    checked = factcheck_items(triaged, workspace_root=ws, repo_root=repo)
    digest = apply_to_workspace(
        checked,
        workspace_root=ws,
        session_id=str(entry["session_id"]),
        session_sha256=str(entry["sha256"]),
        redacted_secret_kinds=list(entry["redacted_secret_kinds"]),
        apply=bool(args.apply),
    )
    print(render_digest(digest, fmt=args.format))
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    examples_dir = SCRIPT_DIR / "examples"
    sample_transcript = examples_dir / "sample-transcript.txt"
    sample_ws = examples_dir / "sample-workspace"

    with tempfile.TemporaryDirectory(prefix="aiwa-vta-demo-") as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "workspace"
        ledger_dir = tmp_path / "ledger"
        shutil.copytree(sample_ws, ws)

        entry = ingest_transcript(
            ledger_dir,
            sample_transcript.read_text(encoding="utf-8"),
            source="synthetic-demo",
            recorded_at="2026-12-21T09:00:00Z",
        )
        triaged = triage_transcript(
            entry["text"],
            default_project="demo",
            workspace_root=ws,
            date_str="2026-12-21",
        )
        checked = factcheck_items(triaged, workspace_root=ws)
        digest = apply_to_workspace(
            checked,
            workspace_root=ws,
            session_id=str(entry["session_id"]),
            session_sha256=str(entry["sha256"]),
            redacted_secret_kinds=list(entry["redacted_secret_kinds"]),
            apply=True,
        )
        digest["demo_note"] = "Executed 100% offline in an isolated temp workspace using bundled synthetic fixtures."
        print(render_digest(digest, fmt=args.format))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice_to_action.py",
        description="AIWA Voice to Action v1 (Beta) — offline transcript ledger, A/B/C triage, read-only fact-check & workspace digest.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run a 100%% offline synthetic demo in a temporary workspace")
    p_demo.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_demo.set_defaults(func=cmd_demo)

    p_ingest = sub.add_parser("ingest", help="Scrub secrets and append transcript/audio to a 0600 ledger")
    p_ingest.add_argument("--ledger-dir", required=True)
    p_ingest.add_argument("--text")
    p_ingest.add_argument("--input-file")
    p_ingest.add_argument("--audio")
    p_ingest.add_argument("--stt-cmd", help="Optional local STT command (receives audio path or replaces {audio})")
    p_ingest.add_argument("--session-id")
    p_ingest.add_argument("--source")
    p_ingest.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_ingest.set_defaults(func=cmd_ingest)

    p_triage = sub.add_parser("triage", help="Extract decisions, tasks & open questions classified into A/B/C")
    p_triage.add_argument("--ledger-dir")
    p_triage.add_argument("--input-file")
    p_triage.add_argument("--workspace")
    p_triage.add_argument("--default-project", default="demo")
    p_triage.add_argument("--llm-cmd", help="Optional local LLM JSON extractor command (reads stdin, prints JSON)")
    p_triage.set_defaults(func=cmd_triage)

    p_fc = sub.add_parser("factcheck", help="Run read-only workspace fact-checker over a triage JSON file")
    p_fc.add_argument("--triage-json", required=True)
    p_fc.add_argument("--workspace", required=True)
    p_fc.add_argument("--repo-root")
    p_fc.set_defaults(func=cmd_factcheck)

    p_apply = sub.add_parser("apply", help="Plan or apply eligible Level-A items from a ledger (dry-run default)")
    p_apply.add_argument("--ledger-dir", required=True)
    p_apply.add_argument("--workspace", required=True)
    p_apply.add_argument("--repo-root")
    p_apply.add_argument("--default-project", default="demo")
    p_apply.add_argument("--llm-cmd")
    p_apply.add_argument("--apply", action="store_true", help="Write eligible Level-A updates to TASKS.md and HANDOFF.md")
    p_apply.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_apply.set_defaults(func=cmd_apply)

    p_pipe = sub.add_parser("pipeline", help="Run full ingest -> triage -> factcheck -> apply/dry-run pipeline")
    p_pipe.add_argument("--ledger-dir", required=True)
    p_pipe.add_argument("--workspace", required=True)
    p_pipe.add_argument("--repo-root")
    p_pipe.add_argument("--default-project", default="demo")
    p_pipe.add_argument("--text")
    p_pipe.add_argument("--input-file")
    p_pipe.add_argument("--audio")
    p_pipe.add_argument("--stt-cmd")
    p_pipe.add_argument("--llm-cmd")
    p_pipe.add_argument("--session-id")
    p_pipe.add_argument("--source")
    p_pipe.add_argument("--apply", action="store_true", help="Write eligible Level-A updates to TASKS.md and HANDOFF.md")
    p_pipe.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_pipe.set_defaults(func=cmd_pipeline)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
