"""Commitments Radar: bilingual EN/RU promise & reply tracker (strictly draft-first).

Operates on normalized local JSON messages from any user-chosen mail/chat adapter.
NEVER sends messages automatically; every suggested reply is marked `draft_only: true`.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

AUTOMATED_SENDER_RE = re.compile(
    r"(?:no[-_.]?reply|donotreply|notifications?@|newsletter@|mailer-daemon|automated@|digest@)",
    re.IGNORECASE,
)
PROMISE_CUES_RE = re.compile(
    r"(?:\bI(?:'ll| will)\s+(?:send|share|review|follow up|prepare|reply|check)\b"
    r"|\bwill\s+get\s+back\b"
    r"|\b(?:пришлю|скину|подготовлю|посмотрю|отвечу|вернусь с|сделаю до)\b)",
    re.IGNORECASE,
)
QUESTION_CUES_RE = re.compile(
    r"(?:\?|\bcould you\b|\bcan you\b|\bplease confirm\b|\blet me know\b|\bподтвердите\b|\bсможешь\b|\bкак думаешь\b)",
    re.IGNORECASE,
)
WAITING_CUES_RE = re.compile(
    r"(?:\bplease let me know\b|\blooking forward to your\b|\bwaiting for your\b|\bжду ответ|\bдайте знать|\bпришлите)",
    re.IGNORECASE,
)


def _parse_iso(ts: str) -> datetime.datetime:
    clean = ts.strip().replace("Z", "+00:00")
    dt = datetime.datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def scan_commitments(
    messages_path: Path,
    *,
    now: datetime.datetime | None = None,
    stale_hours: float = 48.0,
) -> dict[str, Any]:
    """Scan normalized message threads JSON for commitments, unanswered replies & waiting items."""
    st = os.lstat(messages_path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing symlink or non-regular file: {messages_path}")

    ref_now = now or datetime.datetime.now(tz=datetime.timezone.utc)
    data = json.loads(messages_path.read_text(encoding="utf-8"))
    raw_messages = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(raw_messages, list):
        raise ValueError("messages JSON must contain a 'messages' list")

    needs_reply: list[dict[str, Any]] = []
    owner_promises: list[dict[str, Any]] = []
    waiting_on_others: list[dict[str, Any]] = []
    filtered_automated = 0

    for msg in raw_messages:
        if not isinstance(msg, dict):
            continue
        sender = str(msg.get("sender") or "").strip()
        if msg.get("is_automated") or AUTOMATED_SENDER_RE.search(sender):
            filtered_automated += 1
            continue

        direction = str(msg.get("direction") or "inbound").strip().lower()
        replied = bool(msg.get("replied", False))
        ts_raw = str(msg.get("timestamp") or "")
        age_hours = 0.0
        if ts_raw:
            try:
                age_hours = round((ref_now - _parse_iso(ts_raw)).total_seconds() / 3600.0, 1)
            except ValueError:
                age_hours = 0.0

        subject = str(msg.get("subject") or "(no subject)").strip()
        snippet = str(msg.get("snippet") or msg.get("body") or "").strip()
        counterparty = str(msg.get("counterparty") or sender or "contact").strip()
        thread_id = str(msg.get("thread_id") or msg.get("id") or subject[:24])
        project = str(msg.get("project") or "general").strip()

        if direction == "inbound" and not replied:
            if QUESTION_CUES_RE.search(snippet) or age_hours >= stale_hours:
                needs_reply.append(
                    {
                        "thread_id": thread_id,
                        "counterparty": counterparty,
                        "project": project,
                        "subject": subject,
                        "age_hours": age_hours,
                        "overdue": age_hours >= stale_hours,
                        "snippet": snippet[:180],
                        "draft_reply": {
                            "draft_only": True,
                            "auto_send": False,
                            "to": counterparty,
                            "subject": f"Re: {subject}",
                            "suggested_text": (
                                f"Hi {counterparty.split('@')[0]}, thanks for following up on \"{subject}\". "
                                "Reviewing the details now and will share a concrete update shortly."
                            ),
                        },
                    }
                )
        elif direction == "outbound":
            if PROMISE_CUES_RE.search(snippet):
                owner_promises.append(
                    {
                        "thread_id": thread_id,
                        "counterparty": counterparty,
                        "project": project,
                        "subject": subject,
                        "age_hours": age_hours,
                        "snippet": snippet[:180],
                    }
                )
            if not replied and (WAITING_CUES_RE.search(snippet) or age_hours >= stale_hours):
                waiting_on_others.append(
                    {
                        "thread_id": thread_id,
                        "counterparty": counterparty,
                        "project": project,
                        "subject": subject,
                        "age_hours": age_hours,
                        "overdue": age_hours >= stale_hours,
                        "draft_followup": {
                            "draft_only": True,
                            "auto_send": False,
                            "to": counterparty,
                            "subject": f"Re: {subject}",
                            "suggested_text": (
                                f"Hi {counterparty.split('@')[0]}, gently checking in on \"{subject}\" "
                                "in case anything is needed from my side."
                            ),
                        },
                    }
                )

    needs_reply.sort(key=lambda x: x["age_hours"], reverse=True)
    waiting_on_others.sort(key=lambda x: x["age_hours"], reverse=True)

    return {
        "schema": "aiwa-commitments-radar-v1",
        "draft_first_enforced": True,
        "generated_at": ref_now.replace(microsecond=0).isoformat(),
        "stale_threshold_hours": stale_hours,
        "filtered_automated_count": filtered_automated,
        "needs_reply": needs_reply,
        "owner_promises": owner_promises,
        "waiting_on_others": waiting_on_others,
    }
