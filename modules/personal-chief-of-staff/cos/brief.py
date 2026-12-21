"""Morning Brief & Weekly Digest composer (Markdown and JSON)."""

from __future__ import annotations

import datetime
from typing import Any


def compose_morning_brief(
    *,
    today: datetime.date,
    gtd_items: list[dict[str, Any]],
    radar_report: dict[str, Any],
    meeting_briefs: list[dict[str, Any]],
) -> dict[str, Any]:
    focus = [i for i in gtd_items if i["bucket"] == "focus"]
    next_up = [i for i in gtd_items if i["bucket"] == "next"]
    waiting = [i for i in gtd_items if i["bucket"] == "waiting"]
    overdue_tasks = [
        i for i in gtd_items
        if i["bucket"] not in ("done", "dropped") and i.get("due_date") and i["due_date"] < today.isoformat()
    ]

    next_actions: list[str] = []
    if overdue_tasks:
        next_actions.append(f"Clear {len(overdue_tasks)} overdue task(s) first: {overdue_tasks[0]['title']}")
    if radar_report.get("needs_reply"):
        top = radar_report["needs_reply"][0]
        next_actions.append(f"Review draft reply to {top['counterparty']} re: \"{top['subject']}\" ({top['age_hours']}h)")
    if focus:
        next_actions.append(f"Advance top focus item: {focus[0]['title']}")
    elif next_up:
        next_actions.append(f"Promote next task into Focus: {next_up[0]['title']}")

    return {
        "schema": "aiwa-morning-brief-v1",
        "date": today.isoformat(),
        "draft_first_enforced": True,
        "summary_counts": {
            "focus": len(focus),
            "next": len(next_up),
            "waiting": len(waiting),
            "overdue_tasks": len(overdue_tasks),
            "needs_reply": len(radar_report.get("needs_reply", [])),
            "owner_promises": len(radar_report.get("owner_promises", [])),
            "waiting_on_others": len(radar_report.get("waiting_on_others", [])),
            "meetings": len(meeting_briefs),
        },
        "focus_tasks": focus[:5],
        "overdue_tasks": overdue_tasks[:5],
        "commitments_radar": radar_report,
        "meeting_briefs": meeting_briefs,
        "recommended_next_actions": next_actions,
    }


def render_morning_brief_markdown(brief: dict[str, Any]) -> str:
    c = brief["summary_counts"]
    lines = [
        f"# Personal AI Chief of Staff — Morning Brief ({brief['date']})",
        "",
        f"> **Draft-First Safety:** All suggested replies and agendas below are **draft-only** (`auto_send=false`).",
        "",
        f"**Snapshot:** Focus `{c['focus']}` · Next `{c['next']}` · Overdue `{c['overdue_tasks']}` · "
        f"Needs Reply `{c['needs_reply']}` · Promises `{c['owner_promises']}` · Waiting `{c['waiting_on_others']}` · Meetings `{c['meetings']}`",
        "",
        "## 1. Focus & Overdue Tasks",
        "",
    ]
    for t in brief["overdue_tasks"]:
        lines.append(f"- **[OVERDUE {t['due_date']}]** `{t['project']}` — {t['title']}")
    for t in brief["focus_tasks"]:
        due = f" (due {t['due_date']})" if t.get("due_date") else ""
        lines.append(f"- **[FOCUS]** `{t['project']}` — {t['title']}{due}")
    if not brief["overdue_tasks"] and not brief["focus_tasks"]:
        lines.append("- No active focus or overdue tasks.")

    radar = brief["commitments_radar"]
    lines.extend(["", "## 2. Commitments Radar (Draft-First)", ""])
    for item in radar.get("needs_reply", []):
        tag = "OVERDUE" if item["overdue"] else "REPLY"
        lines.append(
            f"- **[{tag} · {item['age_hours']}h]** {item['counterparty']} — *{item['subject']}* "
            f"(draft ready, never auto-sent)"
        )
    for item in radar.get("owner_promises", []):
        lines.append(f"- **[PROMISE]** To {item['counterparty']} — *{item['subject']}*")
    for item in radar.get("waiting_on_others", []):
        lines.append(f"- **[WAITING · {item['age_hours']}h]** {item['counterparty']} — *{item['subject']}*")

    lines.extend(["", "## 3. Pre-Meeting 1-Pagers", ""])
    for mb in brief["meeting_briefs"]:
        lines.append(f"### {mb['start']} — {mb['title']} (`{mb['project']}`)")
        lines.append(f"- Attendees: {', '.join(mb['attendees']) or 'n/a'}")
        lines.append(f"- Linked tasks: {len(mb['linked_tasks'])} | Linked commitments: {len(mb['linked_commitments'])} | Safe wiki notes: {len(mb['wiki_context'])}")
        for pt in mb["draft_agenda"]["points"]:
            lines.append(f"  - Draft agenda: {pt}")

    if brief["recommended_next_actions"]:
        lines.extend(["", "## 4. Recommended Next Actions", ""])
        for act in brief["recommended_next_actions"]:
            lines.append(f"1. {act}")
    lines.append("")
    return "\n".join(lines)
