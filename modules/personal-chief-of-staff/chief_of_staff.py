#!/usr/bin/env python3
"""AIWA Personal AI Chief of Staff CLI (zero-dependency Python 3.9+ stdlib).

Subcommands:
  gtd-sync       Import AIWA `10 Projects/*/TASKS.md` files into local 0600 SQLite GTD store.
  gtd-add        Add or update a task in local GTD store.
  radar          Run Commitments Radar over normalized mail/chat JSON (strictly draft-first).
  meeting-brief  Generate pre-meeting 1-pagers joining Calendar JSON, GTD, Radar & safe Wiki notes.
  morning-brief  Compose a 1-screen morning brief (Markdown or JSON).
  demo           Run a 100% offline end-to-end demo on bundled synthetic data (zero OAuth required).
"""

from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import sys
import tempfile

MODULE_DIR = Path(__file__).resolve().parent
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

from cos.brief import compose_morning_brief, render_morning_brief_markdown  # noqa: E402
from cos.gtd import GtdStore, VALID_BUCKETS, sync_workspace_tasks  # noqa: E402
from cos.meeting_brief import build_meeting_briefs  # noqa: E402
from cos.radar import scan_commitments  # noqa: E402

EXAMPLES_DIR = MODULE_DIR / "examples"


def _parse_date(raw: str | None) -> datetime.date:
    return datetime.date.fromisoformat(raw) if raw else datetime.date.today()


def _parse_now(raw: str | None) -> datetime.datetime:
    if not raw:
        return datetime.datetime.now(tz=datetime.timezone.utc)
    dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def _cmd_gtd_sync(args: argparse.Namespace) -> int:
    with GtdStore(args.db) as store:
        synced = sync_workspace_tasks(args.workspace, store)
        total = len(store.list_items())
    print(json.dumps({"synced_from_tasks_md": synced, "total_gtd_items": total}, indent=2))
    return 0


def _cmd_gtd_add(args: argparse.Namespace) -> int:
    with GtdStore(args.db) as store:
        store.upsert_item(
            item_id=args.id,
            title=args.title,
            bucket=args.bucket,
            project=args.project,
            due_date=args.due,
        )
    print(json.dumps({"ok": True, "id": args.id, "bucket": args.bucket}))
    return 0


def _cmd_radar(args: argparse.Namespace) -> int:
    rep = scan_commitments(args.messages, now=_parse_now(args.now), stale_hours=args.stale_hours)
    print(json.dumps(rep, indent=2))
    return 0


def _cmd_meeting_brief(args: argparse.Namespace) -> int:
    radar = scan_commitments(args.messages, now=_parse_now(args.now)) if args.messages else {}
    items = []
    if args.db and args.db.exists():
        with GtdStore(args.db) as store:
            items = store.list_items()
    briefs = build_meeting_briefs(args.calendar, items, radar, wiki_dir=args.wiki_dir)
    print(json.dumps({"schema": "aiwa-meeting-briefs-v1", "briefs": briefs}, indent=2))
    return 0


def _cmd_morning_brief(args: argparse.Namespace) -> int:
    today = _parse_date(args.today)
    now_dt = _parse_now(args.now or f"{today.isoformat()}T08:30:00Z")
    with GtdStore(args.db) as store:
        if args.workspace:
            sync_workspace_tasks(args.workspace, store)
        items = store.list_items()
    radar = scan_commitments(args.messages, now=now_dt) if args.messages else {"needs_reply": [], "owner_promises": [], "waiting_on_others": []}
    briefs = build_meeting_briefs(args.calendar, items, radar, wiki_dir=args.wiki_dir) if args.calendar else []
    rep = compose_morning_brief(today=today, gtd_items=items, radar_report=radar, meeting_briefs=briefs)
    if args.format == "json":
        print(json.dumps(rep, indent=2))
    else:
        print(render_morning_brief_markdown(rep))
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    demo_today = datetime.date(2026, 12, 21)
    demo_now = datetime.datetime(2026, 12, 21, 8, 30, tzinfo=datetime.timezone.utc)
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "gtd-demo.db"
        with GtdStore(db) as store:
            sync_workspace_tasks(EXAMPLES_DIR / "sample-workspace", store)
            items = store.list_items()
        radar = scan_commitments(EXAMPLES_DIR / "messages.example.json", now=demo_now)
        briefs = build_meeting_briefs(
            EXAMPLES_DIR / "calendar.example.json",
            items,
            radar,
            wiki_dir=EXAMPLES_DIR / "sample-wiki",
        )
        rep = compose_morning_brief(today=demo_today, gtd_items=items, radar_report=radar, meeting_briefs=briefs)
    if args.format == "json":
        print(json.dumps(rep, indent=2))
    else:
        print(render_morning_brief_markdown(rep))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIWA Personal AI Chief of Staff (draft-first, offline-capable)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("gtd-sync", help="Sync AIWA TASKS.md files into local GTD SQLite store")
    p_sync.add_argument("--workspace", type=Path, required=True)
    p_sync.add_argument("--db", type=Path, required=True)

    p_add = sub.add_parser("gtd-add", help="Add or update a personal GTD task")
    p_add.add_argument("--db", type=Path, required=True)
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--bucket", choices=VALID_BUCKETS, default="inbox")
    p_add.add_argument("--project", default="general")
    p_add.add_argument("--due")

    p_rad = sub.add_parser("radar", help="Run Commitments Radar on normalized messages JSON")
    p_rad.add_argument("--messages", type=Path, required=True)
    p_rad.add_argument("--now")
    p_rad.add_argument("--stale-hours", type=float, default=48.0)

    p_mb = sub.add_parser("meeting-brief", help="Build pre-meeting 1-pagers from Calendar + GTD + Radar + Wiki")
    p_mb.add_argument("--calendar", type=Path, required=True)
    p_mb.add_argument("--db", type=Path)
    p_mb.add_argument("--messages", type=Path)
    p_mb.add_argument("--wiki-dir", type=Path)
    p_mb.add_argument("--now")

    p_br = sub.add_parser("morning-brief", help="Compose morning brief (Markdown or JSON)")
    p_br.add_argument("--db", type=Path, required=True)
    p_br.add_argument("--workspace", type=Path)
    p_br.add_argument("--messages", type=Path)
    p_br.add_argument("--calendar", type=Path)
    p_br.add_argument("--wiki-dir", type=Path)
    p_br.add_argument("--today")
    p_br.add_argument("--now")
    p_br.add_argument("--format", choices=("markdown", "json"), default="markdown")

    p_demo = sub.add_parser("demo", help="Run 100%% offline end-to-end demo on bundled synthetic fixtures")
    p_demo.add_argument("--format", choices=("markdown", "json"), default="markdown")

    args = parser.parse_args(argv)
    return {
        "gtd-sync": _cmd_gtd_sync,
        "gtd-add": _cmd_gtd_add,
        "radar": _cmd_radar,
        "meeting-brief": _cmd_meeting_brief,
        "morning-brief": _cmd_morning_brief,
        "demo": _cmd_demo,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
