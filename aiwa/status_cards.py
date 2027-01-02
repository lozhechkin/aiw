"""Phone-friendly shareable project status cards and selected-project index (DEV-11 / DEV-12)."""

import datetime
import re
from urllib.parse import urlsplit

ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s<>()]+)\)", re.ASCII | re.IGNORECASE)
BARE_URL_RE = re.compile(r"https?://[^\s<>()\"'`]+", re.ASCII | re.IGNORECASE)
DEFAULT_STALE_DAYS = 7


def _clean_shareable_url(raw_url):
    trimmed = raw_url.rstrip(".,;:!?")
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return trimmed


# Withhold the whole field because a path may contain spaces.
LOCAL_REFERENCE_RE = re.compile(
    r"(?:file:/{1,3}|(?<![\w/])(?:/[\w.~]|~[/\\]|\$(?:HOME|\{HOME\})|"
    r"%USERPROFILE%|[A-Za-z]:[/\\]|\\\\[^\s]))", re.IGNORECASE
)


def _url_has_credentials(raw_url):
    trimmed = raw_url.rstrip(".,;:!?")
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return True
    return parsed.username is not None or parsed.password is not None


def shareable_text(text):
    for match in BARE_URL_RE.finditer(text):
        if _url_has_credentials(match.group(0)):
            return "[credentialed URL omitted]"
    without_web_urls = BARE_URL_RE.sub("", text)
    return "[local reference omitted]" if LOCAL_REFERENCE_RE.search(without_web_urls) else text


def extract_project_links(project_md_text, repository_url=None):
    """Extract shareable HTTP/HTTPS links from PROJECT.md, excluding local paths and credentials."""
    links = []
    seen = set()

    for match in MARKDOWN_LINK_RE.finditer(project_md_text):
        label = " ".join(match.group(1).split())
        url = _clean_shareable_url(match.group(2))
        if url and url not in seen:
            seen.add(url)
            links.append({"label": shareable_text(label) or url, "url": url})

    stripped_md = MARKDOWN_LINK_RE.sub("", project_md_text)
    for match in BARE_URL_RE.finditer(stripped_md):
        url = _clean_shareable_url(match.group(0))
        if url and url not in seen:
            seen.add(url)
            links.append({"label": url, "url": url})

    if repository_url:
        repo_clean = _clean_shareable_url(repository_url)
        if repo_clean and repo_clean not in seen:
            seen.add(repo_clean)
            links.append({"label": "Code repository", "url": repo_clean})
    return links


def parse_handoff_date(raw_date):
    if not isinstance(raw_date, str):
        return None
    cleaned = raw_date.strip()
    if not ISO_DATE_RE.fullmatch(cleaned):
        return None
    try:
        datetime.date.fromisoformat(cleaned)
    except ValueError:
        return None
    return cleaned


def build_status_card(
    slug,
    goal,
    project_md_text,
    tasks,
    task_counts,
    handoff,
    repository_url=None,
    staleness=None,
    checkout_status=None,
):
    """Build a deterministic, shareable status card with zero machine-local paths."""
    links = extract_project_links(project_md_text, repository_url=repository_url)
    last_updated = parse_handoff_date(handoff.get("Date", ""))
    verified_raw = (handoff.get("Last verified result") or "").strip()
    reported_raw = (handoff.get("Last reported result") or "").strip()
    last_result = verified_raw or reported_raw
    evidence = (handoff.get("Evidence") or "").strip()
    blocker = (handoff.get("Open questions or blockers") or "").strip()
    next_action = (handoff.get("Next action") or "").strip()
    open_tasks = [
        {
            "task": shareable_text(item["task"]),
            "status": shareable_text(item["status"]),
            "owner": shareable_text(item["owner"]),
            "nextAction": shareable_text(item["nextAction"]),
        }
        for item in tasks
        if item["status"].lower() != "done"
    ]
    from . import markdown_docs
    verification = markdown_docs.summarize_handoff_verification(handoff)
    raw_stale = staleness if isinstance(staleness, dict) else {"stale": False, "warnings": []}
    is_stale = bool(raw_stale.get("stale"))
    safe_warnings = [shareable_text(str(w)) for w in (raw_stale.get("warnings") or [])]
    if checkout_status == "invalid":
        code_state = "checkout_unavailable"
        current_verification = "unknown"
    elif checkout_status == "identity_mismatch":
        code_state = "identity_mismatch"
        current_verification = "unknown"
    elif is_stale:
        code_state = "changed_since_verification"
        current_verification = "stale"
    else:
        code_state = "current"
        current_verification = "verified" if verification.get("verified") else "unverified"
    return {
        "project": slug,
        "goal": shareable_text((goal or "").strip()),
        "lastUpdated": last_updated,
        "lastUpdatedStatus": "recorded" if last_updated else "missing",
        "lastVerifiedResult": (shareable_text(verified_raw) or None) if verification.get("verified") else None,
        "lastReportedResult": shareable_text(last_result) or None,
        "verification": verification,
        "checkoutStatus": checkout_status,
        "currentVerification": current_verification,
        "staleness": {"stale": is_stale, "warnings": safe_warnings},
        "codeState": code_state,
        "evidence": shareable_text(evidence) or None,
        "blocker": shareable_text(blocker) or None,
        "nextAction": shareable_text(next_action) or None,
        "taskCounts": dict(task_counts),
        "openWork": open_tasks,
        "links": links,
        "projectDocuments": [
            f"10 Projects/{slug}/PROJECT.md",
            f"10 Projects/{slug}/TASKS.md",
            f"10 Projects/{slug}/HANDOFF.md",
        ],
    }


def render_status_card_markdown(card):
    """Render a mobile-scannable Markdown card (no wide tables, no machine-local paths)."""
    updated_label = card["lastUpdated"] if card["lastUpdated"] else "missing (no ISO date recorded)"
    result_label = card["lastVerifiedResult"] or card.get("lastReportedResult") or "Not yet recorded."
    blocker_label = card["blocker"] or "None recorded."
    next_label = card["nextAction"] or "Not recorded."
    counts = card["taskCounts"]
    verification = card.get("verification") or {}
    v_status = verification.get("status")
    if v_status == "failed":
        result_heading = "Last reported result (verification FAILED)"
    elif not verification.get("verified") and card.get("lastReportedResult"):
        result_heading = "Last reported result (unverified)"
    else:
        result_heading = "Last verified result"

    lines = [
        f"# {card['project']} — Status card",
        "",
        f"- **Last recorded update:** {updated_label}",
        f"- **{result_heading}:** {result_label}",
    ]
    if (v_status == "failed" or not verification.get("verified")) and card.get("evidence"):
        lines.append(f"- **Evidence:** {card['evidence']}")
    code_state = card.get("codeState")
    if code_state == "checkout_unavailable":
        lines.append("- **Current checkout:** Unavailable — reconnect with checkout-rebind and re-verify.")
    elif code_state == "identity_mismatch":
        lines.append("- **Current checkout:** Repository identity mismatch — verify before continuing.")
    elif (card.get("staleness") or {}).get("stale"):
        lines.append("- **Current checkout:** Changed after verification — reverification required.")
    lines.extend([
        f"- **Blocker / open question:** {blocker_label}",
        f"- **Next action:** {next_label}",
        f"- **Open work:** {len(card['openWork'])} active (open={counts['open']}, in_progress={counts['in_progress']}, in_review={counts['in_review']}, done={counts['done']})",
    ])
    if card["goal"]:
        lines.extend(["", "## Goal", "", card["goal"]])

    lines.extend(["", "## Open work"])
    if card["openWork"]:
        for item in card["openWork"]:
            lines.append(f"- **[{item['status']}]** {item['task']} — next: {item['nextAction']}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Key document links"])
    if card["links"]:
        for link in card["links"]:
            if link["label"] == link["url"]:
                lines.append(f"- {link['url']}")
            else:
                lines.append(f"- [{link['label']}]({link['url']})")
    else:
        lines.append("- No external document links recorded in PROJECT.md.")

    lines.extend(["", "## Workspace files (relative)"])
    for rel in card["projectDocuments"]:
        lines.append(f"- `{rel}`")
    return "\n".join(lines) + "\n"


def evaluate_freshness(card, observed_date_str, stale_days=DEFAULT_STALE_DAYS):
    if stale_days < 0:
        raise ValueError("--stale-days must be zero or positive.")
    observed_date = datetime.date.fromisoformat(observed_date_str)
    if card["lastUpdated"] is None:
        return "missing", None, "missing update date"
    if not (card["lastVerifiedResult"] or card.get("lastReportedResult")):
        project_date = datetime.date.fromisoformat(card["lastUpdated"])
        age = (observed_date - project_date).days
        return "missing", age, "missing verified result"
    project_date = datetime.date.fromisoformat(card["lastUpdated"])
    age = (observed_date - project_date).days
    if age < 0:
        return "future-dated", age, f"update date is {-age}d after observation date"
    if age > stale_days:
        return "stale", age, f"stale ({age}d > {stale_days}d)"
    return "fresh", age, f"fresh ({age}d)"


def build_status_index(cards, observed_date_str, stale_days=DEFAULT_STALE_DAYS, card_base_url=None):
    """Build a read-only index of explicitly selected project status cards."""
    if card_base_url is not None:
        cleaned = _clean_shareable_url(card_base_url)
        if not cleaned or not cleaned.startswith("https://"):
            raise ValueError("Use an HTTPS --card-base-url without embedded credentials.")
        base = cleaned.rstrip("/") + "/"
    else:
        base = "cards/"

    entries = []
    counts = {"fresh": 0, "stale": 0, "missing": 0, "future-dated": 0}
    for card in cards:
        freshness, age_days, reason = evaluate_freshness(card, observed_date_str, stale_days=stale_days)
        counts[freshness] += 1
        code_stale = bool((card.get("staleness") or {}).get("stale"))
        code_state = card.get("codeState") or ("changed_since_verification" if code_stale else "current")
        entries.append({
            "project": card["project"],
            "cardLink": f"{base}{card['project']}.md",
            "lastProjectUpdate": card["lastUpdated"],
            "freshness": freshness,
            "ageDays": age_days,
            "freshnessReason": reason,
            "checkoutStatus": card.get("checkoutStatus"),
            "currentVerification": card.get("currentVerification"),
            "codeStale": code_stale,
            "codeState": code_state,
            "openWorkCount": len(card["openWork"]),
            "blocker": card["blocker"],
            "nextAction": card["nextAction"],
        })
    return {
        "observedDate": observed_date_str,
        "stalenessRule": (
            f"A project is 'missing' when HANDOFF.md lacks a valid YYYY-MM-DD Date or verified result; "
            f"'stale' when (observedDate - lastProjectUpdate) > {stale_days} day(s); "
            f"'future-dated' when lastProjectUpdate > observedDate; otherwise 'fresh'."
        ),
        "staleDays": stale_days,
        "selectedProjects": [card["project"] for card in cards],
        "freshnessCounts": counts,
        "entries": entries,
    }


def render_status_index_markdown(index_data):
    lines = [
        "# Project status index",
        "",
        f"- **Observation date:** {index_data['observedDate']}",
        f"- **Selected projects:** {len(index_data['entries'])}",
        f"- **Staleness rule:** {index_data['stalenessRule']}",
        "",
        "## Selected projects",
    ]
    for entry in index_data["entries"]:
        updated = entry["lastProjectUpdate"] or "missing"
        blocker = entry["blocker"] or "None recorded."
        next_step = entry["nextAction"] or "Not recorded."
        checkout_notice = []
        if entry.get("codeState") == "checkout_unavailable":
            checkout_notice = ["- **Current checkout:** Unavailable — reconnect with checkout-rebind and re-verify."]
        elif entry.get("codeState") == "identity_mismatch":
            checkout_notice = ["- **Current checkout:** Repository identity mismatch — verify before continuing."]
        elif entry.get("codeStale"):
            checkout_notice = ["- **Current checkout:** Changed after verification — reverification required."]
        lines.extend([
            "",
            f"### [{entry['project']}]({entry['cardLink']})",
            f"- **Status freshness:** {entry['freshness']} ({entry['freshnessReason']})",
            *checkout_notice,
            f"- **Last project update:** {updated}",
            f"- **Open work:** {entry['openWorkCount']} active task(s)",
            f"- **Blocker:** {blocker}",
            f"- **Next action:** {next_step}",
        ])
    return "\n".join(lines) + "\n"
