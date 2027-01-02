#!/usr/bin/env python3
"""Portable Dynamic Workflows CLI (plan, run, status, list, pause, resume, cancel, demo)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from workflow_engine import PortableWorkflowEngine, WorkflowStore, redact_secrets  # noqa: E402

DEFAULT_DEMO_DAG = _HERE / "examples" / "diamond-dag.example.json"
DEFAULT_DEMO_QUOTAS = _HERE / "examples" / "quotas.example.json"
MAX_JSON_BYTES = 256 * 1024


def _load_json(path_str: str) -> object:
    p = Path(path_str).expanduser()
    if p.is_symlink():
        raise ValueError(f"refusing symlinked JSON file: {path_str}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(p), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"JSON path must be a regular file: {path_str}")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(MAX_JSON_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError(f"JSON file exceeds {MAX_JSON_BYTES} bytes")
    return json.loads(raw.decode("utf-8"))


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aiwa-workflow", description="Portable Multi-Provider Dynamic Workflows CLI (Public Beta)")
    p.add_argument("--db", default="", help="Path to 0600 SQLite workflow state DB (optional for 'demo' — uses an auto-cleaned temp DB)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_plan = sub.add_parser("plan", help="Plan a Shadow (default) or Opt-in workflow DAG")
    s_plan.add_argument("--project", required=True)
    s_plan.add_argument("--goal", required=True)
    s_plan.add_argument("--mode", default="shadow", choices=["shadow", "opt-in"])
    s_plan.add_argument("--privacy", default="personal", choices=["public", "personal", "confidential"])
    s_plan.add_argument("--steps-json", default="", help="Optional custom DAG JSON file")
    s_plan.add_argument("--quotas-json", default="", help="Optional FinOps quotas JSON file")

    s_run = sub.add_parser("run", help="Run an opt-in workflow (--dry-run for deterministic offline verification)")
    s_run.add_argument("workflow_id")
    s_run.add_argument("--dry-run", action="store_true", help="Execute explicit dry-run without external CLIs")
    s_run.add_argument("--quotas-json", default="")

    s_st = sub.add_parser("status", help="Inspect a workflow by ID")
    s_st.add_argument("workflow_id")

    s_ls = sub.add_parser("list", help="List recent workflows")
    s_ls.add_argument("--limit", type=int, default=20)

    for act in ("pause", "resume", "cancel"):
        sa = sub.add_parser(act, help=f"{act.title()} a workflow")
        sa.add_argument("workflow_id")

    sub.add_parser("demo", help="Run a reproducible multi-provider Diamond DAG dry-run demo")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    tmp_ctx = None
    try:
        db_path = args.db
        if not db_path:
            if args.cmd == "demo":
                tmp_ctx = tempfile.TemporaryDirectory(prefix="aiwa-workflow-demo-")
                db_path = str(Path(tmp_ctx.name) / "workflows.db")
            else:
                raise ValueError("--db is required for non-demo commands.")
        eng = PortableWorkflowEngine(WorkflowStore(db_path))
        if args.cmd == "plan":
            steps = _load_json(args.steps_json) if args.steps_json else None
            quotas = _load_json(args.quotas_json) if args.quotas_json else None
            out = {"ok": True, "workflow": eng.plan_workflow(project=args.project, goal=args.goal, mode=args.mode, privacy_class=args.privacy, custom_steps=steps, live_quotas=quotas)}  # type: ignore[arg-type]
        elif args.cmd == "run":
            quotas = _load_json(args.quotas_json) if args.quotas_json else None
            out = eng.run_workflow(args.workflow_id, live_quotas=quotas, dry_run=bool(args.dry_run))  # type: ignore[arg-type]
        elif args.cmd == "status":
            out = {"ok": True, "workflow": eng.get_workflow(args.workflow_id)}
        elif args.cmd == "list":
            out = {"ok": True, "workflows": eng.list_workflows(limit=args.limit)}
        elif args.cmd == "pause":
            out = {"ok": True, "workflow": eng.pause(args.workflow_id)}
        elif args.cmd == "resume":
            out = {"ok": True, "workflow": eng.resume(args.workflow_id)}
        elif args.cmd == "cancel":
            out = {"ok": True, "workflow": eng.cancel(args.workflow_id)}
        else:
            steps = _load_json(str(DEFAULT_DEMO_DAG))
            quotas = _load_json(str(DEFAULT_DEMO_QUOTAS))
            wf = eng.plan_workflow(project="demo-app", goal="Diamond multi-provider workflow demo", mode="opt-in", custom_steps=steps, live_quotas=quotas)  # type: ignore[arg-type]
            out = eng.run_workflow(wf["id"], live_quotas=quotas, dry_run=True)  # type: ignore[arg-type]
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok", True) else 1
    except (KeyError, ValueError, PermissionError, OSError) as exc:
        print(json.dumps({"ok": False, "error": redact_secrets(str(exc))}), file=sys.stderr)
        return 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
