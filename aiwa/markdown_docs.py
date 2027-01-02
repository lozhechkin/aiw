"""Pure Markdown parsing, validation, and formatting helpers for AIWA project files."""

import re
import unicodedata

HANDOFF_KEYS = (
    "Date",
    "Last verified result",
    "Evidence",
    "Decisions",
    "Open questions or blockers",
    "Next action",
)


def validate_single_line_text(value, field_name, required=True):
    if not isinstance(value, str):
        raise ValueError(f"Expected text for {field_name}.")
    if any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in value):
        raise ValueError(f"Use single-line plain text without control characters for {field_name}.")
    cleaned = value.strip()
    if required and not cleaned:
        raise ValueError(f"Provide a non-empty value for {field_name}.")
    return cleaned


def validate_multiline_body(value, field_name):
    if not isinstance(value, str):
        raise ValueError(f"Expected text for {field_name}.")
    for ch in value:
        if ch in "\n\r\t":
            continue
        if unicodedata.category(ch) in {"Cc", "Zl", "Zp", "Cs"}:
            raise ValueError(f"Use plain text without unsupported control characters for {field_name}.")
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError(f"Provide a non-empty value for {field_name}.")
    return normalized


def extract_project_goal(text):
    lines = text.splitlines()
    collecting = False
    collected = []
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("## "):
            if collecting:
                break
            if stripped.lower() == "## goal":
                collecting = True
            continue
        if collecting:
            collected.append(raw)
    return "\n".join(collected).strip()


_EVIDENCE_CMD_FAILED_RE = re.compile(r"(?:^|\s|\|\s)\[failed:\s+cmd\s+exit=(?:-?\d+|invalidated)(?:\s+[a-z0-9_]+=[A-Za-z0-9_.-]+)*\]\s*$")
_EVIDENCE_CMD_PASSED_RE = re.compile(r"(?:^|\s|\|\s)\[verified:\s+cmd\s+exit=0(?:\s+[a-z0-9_]+=[A-Za-z0-9_.-]+)*\]\s*$")
_EVIDENCE_CHECKED_RE = re.compile(r"(?:^|\s)\[checked:\s+[^\]]+\](?:\s*\|\s*\[(?:verified|failed):\s+cmd\b[^\]]*\])?\s*$")
_EVIDENCE_UNVERIFIED_RE = re.compile(r"(?:^|\s)\[unverified:\s+[^\]]+\](?:\s*\|\s*\[(?:verified|failed):\s+cmd\b[^\]]*\])?\s*$")


def _extract_evidence_flags(evidence):
    """Parse ONLY structured CLI verification suffix tags, never matching arbitrary filenames."""
    ev = (evidence or "").strip()
    cmd_failed = bool(_EVIDENCE_CMD_FAILED_RE.search(ev))
    cmd_passed = bool(_EVIDENCE_CMD_PASSED_RE.search(ev))
    ev_unverified = bool(_EVIDENCE_UNVERIFIED_RE.search(ev))
    ev_checked = bool(_EVIDENCE_CHECKED_RE.search(ev))
    return cmd_failed, cmd_passed, ev_unverified, ev_checked


def parse_handoff_text(text):
    fields = {key: "" for key in HANDOFF_KEYS}
    fields["Last reported result"] = ""
    current = None
    for raw_line in text.splitlines():
        matched_key = None
        if raw_line.startswith("- Last reported result:"):
            matched_key = "Last reported result"
            fields["Last reported result"] = raw_line[len("- Last reported result:"):].strip()
            current = matched_key
        else:
            for key in HANDOFF_KEYS:
                prefix = f"- {key}:"
                if raw_line.startswith(prefix):
                    matched_key = key
                    fields[key] = raw_line[len(prefix):].strip()
                    current = key
                    break
        if matched_key is not None:
            continue
        if current is not None and (raw_line.startswith("  ") or raw_line.startswith("\t")):
            extra = raw_line.strip()
            if extra:
                fields[current] = f"{fields[current]}\n{extra}".strip()
        elif raw_line.strip():
            current = None
    cmd_failed, _cmd_passed, ev_unverified, _ev_checked = _extract_evidence_flags(fields.get("Evidence", ""))
    if (cmd_failed or ev_unverified) and fields["Last verified result"]:
        if not fields["Last reported result"]:
            fields["Last reported result"] = fields["Last verified result"]
        fields["Last verified result"] = ""
    return fields


def split_markdown_table_row(raw_line):
    stripped = raw_line.strip()
    if len(stripped) < 2 or not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    trailing_slashes = 0
    idx = len(stripped) - 2
    while idx >= 1 and stripped[idx] == "\\":
        trailing_slashes += 1
        idx -= 1
    if trailing_slashes % 2 == 1:
        return None
    inner = stripped[1:-1]
    cells = []
    buf = []
    pos = 0
    length = len(inner)
    while pos < length:
        if inner[pos] == "\\":
            run = 0
            while pos + run < length and inner[pos + run] == "\\":
                run += 1
            if pos + run < length and inner[pos + run] == "|":
                buf.append("\\" * (run // 2))
                if run % 2 == 1:
                    buf.append("|")
                else:
                    cells.append("".join(buf).strip())
                    buf = []
                pos += run + 1
                continue
            buf.append("\\" * run)
            pos += run
            continue
        if inner[pos] == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(inner[pos])
        pos += 1
    cells.append("".join(buf).strip())
    return cells


def is_table_delimiter_row(cells, expected_columns):
    if len(cells) != expected_columns:
        return False
    for cell in cells:
        if not cell or not set(cell) <= {"-", ":"} or "-" not in cell:
            return False
        if cell.count(":") > 2 or ":" in cell[1:-1]:
            return False
    return True


def is_task_table_header(cells):
    if len(cells) != 5:
        return False
    normalized = tuple(" ".join(cell.lower().split()) for cell in cells)
    return (
        normalized[0] == "task"
        and normalized[1] == "owner"
        and normalized[2] in {"evidence of completion", "evidence"}
        and normalized[3] == "status"
        and normalized[4] in {"blocker or next action", "next action"}
    )


def iter_markdown_tables_with_spans(text):
    blocks = []
    current = []
    start_line = None
    end_line = None
    fence_char = None
    fence_len = 0
    for idx, raw_line in enumerate(text.splitlines()):
        # At most three leading spaces are allowed on a Markdown fence or table.
        line = re.sub(r"^ {0,3}", "", raw_line)
        if fence_char is not None:
            if line.startswith(fence_char * fence_len) and not line.lstrip(fence_char).strip(" \t"):
                fence_char = None
                fence_len = 0
            continue
        if line.startswith("```") or line.startswith("~~~"):
            ch = line[0]
            run = len(line) - len(line.lstrip(ch))
            if not (ch == "`" and "`" in line[run:]):
                if current:
                    blocks.append((current, start_line, end_line))
                    current = []
                    start_line = None
                    end_line = None
                fence_char = ch
                fence_len = run
                continue
        row = split_markdown_table_row(line) if line.startswith("|") else None
        if row is not None:
            if not current:
                start_line = idx
            current.append(row)
            end_line = idx
        elif current:
            blocks.append((current, start_line, end_line))
            current = []
            start_line = None
            end_line = None
    if current:
        blocks.append((current, start_line, end_line))
    return blocks


def iter_markdown_tables(text):
    return [table for table, _, _ in iter_markdown_tables_with_spans(text)]


def escape_markdown_table_cell(text):
    return re.sub(r"(\\*)\|", lambda match: match.group(1) * 2 + r"\|", text)


def format_task_row(task, owner, evidence, status, next_action):
    return (
        f"| {escape_markdown_table_cell(task)} "
        f"| {escape_markdown_table_cell(owner)} "
        f"| {escape_markdown_table_cell(evidence)} "
        f"| {escape_markdown_table_cell(status)} "
        f"| {escape_markdown_table_cell(next_action)} |"
    )


PLACEHOLDER_NEXT_ACTIONS = frozenset({
    "Define the first small task",
    "Define the first small task.",
})


def is_placeholder_task_row(task, owner, evidence, status, next_action=None):
    base = (
        task == "Example"
        and owner == "Owner"
        and evidence == "One verified result file"
        and status == "Open"
    )
    if not base:
        return False
    if next_action is None:
        return True
    return next_action.strip() in PLACEHOLDER_NEXT_ACTIONS


def iter_task_rows_with_lines(text):
    rows = []
    for table, start_line, _ in iter_markdown_tables_with_spans(text):
        if len(table) < 2 or not is_task_table_header(table[0]) or not is_table_delimiter_row(table[1], 5):
            continue
        for offset, cells in enumerate(table[2:]):
            if len(cells) != 5:
                continue
            task, owner, evidence, status, next_action = cells
            if is_placeholder_task_row(task, owner, evidence, status, next_action):
                continue
            rows.append((
                start_line + 2 + offset,
                {
                    "task": task,
                    "owner": owner,
                    "evidence": evidence,
                    "status": status,
                    "nextAction": next_action,
                },
            ))
    return rows


def insert_task_table_row(text, row_line):
    insert_at = None
    for table, _, end_line in iter_markdown_tables_with_spans(text):
        if len(table) >= 2 and is_task_table_header(table[0]) and is_table_delimiter_row(table[1], 5):
            insert_at = end_line + 1
            break
    if insert_at is None:
        raise ValueError("TASKS.md does not contain a valid task table.")
    lines = text.splitlines(keepends=True)
    contents = text.splitlines()
    previous = lines[insert_at - 1]
    ending = previous[len(contents[insert_at - 1]):]
    if ending:
        lines.insert(insert_at, row_line + ending)
    else:
        # Preserve the absence of a final newline, using the header's line ending.
        header_ending = lines[insert_at - 2][len(contents[insert_at - 2]):]
        lines.append(header_ending + row_line)
    return "".join(lines)


TASK_STATUS_BUCKETS = ("open", "in_progress", "in_review", "done", "other")


def classify_task_status(status):
    lowered = " ".join(status.lower().replace("-", " ").replace("_", " ").split())
    if lowered == "done":
        return "done"
    if lowered == "in review":
        return "in_review"
    if lowered == "in progress":
        return "in_progress"
    if lowered == "open":
        return "open"
    return "other"


def normalize_task_status_filter(value):
    cleaned = validate_single_line_text(value, "--status")
    normalized = "_".join(cleaned.lower().replace("-", " ").replace("_", " ").split())
    if normalized not in TASK_STATUS_BUCKETS:
        raise ValueError(
            "Invalid --status filter; choose from: open, in_progress, in_review, done, other."
        )
    return normalized


def has_valid_task_table(text):
    return any(
        len(table) >= 2 and is_task_table_header(table[0]) and is_table_delimiter_row(table[1], 5)
        for table in iter_markdown_tables(text)
    )


def has_valid_or_legacy_task_table(text):
    """Accept canonical 5-column task tables or legacy v0.5 5-column Markdown tables with valid delimiter rows."""
    if has_valid_task_table(text):
        return True
    return any(
        len(table) >= 2
        and len(table[0]) == 5
        and " ".join(table[0][0].lower().split()) == "task"
        and is_table_delimiter_row(table[1], 5)
        for table in iter_markdown_tables(text)
    )


def repair_missing_task_table_separator(text):
    """Insert a missing 5-column delimiter row directly beneath a recognized task table header.

    Returns (repaired_text, True) if unambiguous recovery succeeded, else (None, False).
    """
    if has_valid_task_table(text):
        return None, False
    lines = text.splitlines(keepends=True)
    for table, start_line, _end_line in iter_markdown_tables_with_spans(text):
        if table and is_task_table_header(table[0]):
            if len(table) < 2 or not is_table_delimiter_row(table[1], 5):
                newline = "\r\n" if lines[start_line].endswith("\r\n") else "\n"
                if not lines[start_line].endswith(("\n", "\r")):
                    lines[start_line] = lines[start_line] + newline
                lines.insert(start_line + 1, "| --- | --- | --- | --- | --- |" + newline)
                repaired = "".join(lines)
                if has_valid_task_table(repaired):
                    return repaired, True
    return None, False


def find_malformed_task_rows(text):
    """Return list of (1-based line_no, cell_count) for rows in a TASKS.md task table without 5 cells or broken delimiters."""
    malformed = []
    lines = text.splitlines()
    for table, start_line, end_line in iter_markdown_tables_with_spans(text):
        if len(table) < 2 or not is_task_table_header(table[0]) or not is_table_delimiter_row(table[1], 5):
            continue
        for offset, cells in enumerate(table[2:]):
            if len(cells) != 5:
                malformed.append((start_line + 2 + offset + 1, len(cells)))
        # Catch broken table lines immediately attached to the task table (missing trailing or leading pipe)
        scan_idx = end_line + 1
        while scan_idx < len(lines):
            candidate = re.sub(r"^ {0,3}", "", lines[scan_idx]).strip()
            if not candidate or candidate.startswith("#"):
                break
            if candidate.startswith("|") or candidate.count("|") >= 2:
                if split_markdown_table_row(candidate) is None:
                    malformed.append((scan_idx + 1, 0))
                scan_idx += 1
                continue
            break
    return malformed


def remove_placeholder_task_row(text):
    """Remove only an unedited template Example placeholder row from TASKS.md while preserving all other text & sections."""
    lines = text.splitlines(keepends=True)
    for table, start_line, _ in iter_markdown_tables_with_spans(text):
        if len(table) < 2 or not is_task_table_header(table[0]) or not is_table_delimiter_row(table[1], 5):
            continue
        for offset, cells in enumerate(table[2:]):
            if len(cells) == 5 and is_placeholder_task_row(cells[0], cells[1], cells[2], cells[3], cells[4]):
                del lines[start_line + 2 + offset]
                return "".join(lines)
    return text


def repair_glued_task_rows(text):
    """Deterministically recover v1.5.0 glued `||` task rows in TASKS.md when unambiguous.

    Returns (repaired_text, rows_recovered) or (None, 0) if no unambiguous glued rows exist.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.splitlines()
    rebuilt = []
    recovered = 0
    changed = False
    in_task_table = False
    saw_delim = False
    for line in lines:
        stripped = line.strip()
        cells = split_markdown_table_row(stripped) if stripped.startswith("|") else None
        if cells is None:
            in_task_table = False
            saw_delim = False
            rebuilt.append(line)
            continue
        if not in_task_table:
            if is_task_table_header(cells):
                in_task_table = True
                saw_delim = False
            rebuilt.append(line)
            continue
        if not saw_delim:
            if is_table_delimiter_row(cells, 5):
                saw_delim = True
            else:
                in_task_table = False
            rebuilt.append(line)
            continue
        if len(cells) == 5:
            rebuilt.append(line)
            continue
        # Candidate glued row from v1.5.0 adopt (`| ... || ... |`): split strictly on `||`
        if "||" not in stripped:
            return None, 0
        parts = stripped.split("||")
        fixed_rows = []
        for idx, part in enumerate(parts):
            seg = part.strip()
            if not seg.startswith("|"):
                seg = "|" + seg
            if not seg.endswith("|"):
                seg = seg + "|"
            seg_cells = split_markdown_table_row(seg)
            if seg_cells is None or len(seg_cells) != 5:
                return None, 0
            fixed_rows.append(format_task_row(*seg_cells))
        rebuilt.extend(fixed_rows)
        recovered += len(fixed_rows)
        changed = True
    if not changed:
        return None, 0
    repaired = "\n".join(rebuilt) + "\n"
    if find_malformed_task_rows(repaired):
        return None, 0
    return repaired, recovered


def find_duplicate_tasks(text):
    """Return list of duplicate task groups (normalized title appearing >1 time in TASKS.md)."""
    grouped = {}
    for line_idx, item in iter_task_rows_with_lines(text):
        key = item["task"].strip().lower()
        grouped.setdefault(key, []).append({"line": line_idx + 1, **item})
    duplicates = []
    for key, entries in grouped.items():
        if len(entries) > 1:
            statuses = [e["status"] for e in entries]
            duplicates.append({
                "task": entries[0]["task"],
                "count": len(entries),
                "statuses": statuses,
                "hasStatusConflict": len({s.lower() for s in statuses}) > 1,
                "rows": entries,
            })
    return duplicates


_STATUS_RANK = {"done": 4, "in_review": 3, "in_progress": 2, "open": 1, "other": 0}


def dedupe_task_rows(text):
    """Deterministically deduplicate identical task titles keeping the highest-progress row (Done > In Review > In Progress > Open)."""
    dups = find_duplicate_tasks(text)
    if not dups:
        return None, 0
    lines_to_drop = set()
    for grp in dups:
        rows = grp["rows"]
        # Pick highest-progress status; break ties by latest line (most recent close/update)
        best = max(rows, key=lambda r: (_STATUS_RANK.get(classify_task_status(r["status"]), 0), r["line"]))
        for r in rows:
            if r["line"] != best["line"]:
                lines_to_drop.add(r["line"] - 1)
    if not lines_to_drop:
        return None, 0
    raw_lines = text.splitlines(keepends=True)
    rebuilt = "".join(ln for idx, ln in enumerate(raw_lines) if idx not in lines_to_drop)
    return rebuilt, len(lines_to_drop)


def summarize_handoff_verification(handoff):
    """Build a single canonical verification status dict from a parsed HANDOFF.md mapping."""
    verified_text = (handoff.get("Last verified result") or "").strip()
    reported_text = (handoff.get("Last reported result") or "").strip()
    result_text = verified_text or reported_text
    evidence = (handoff.get("Evidence") or "").strip()
    if not result_text:
        return {
            "status": "pending",
            "verified": False,
            "evidenceStatus": None,
            "commandStatus": None,
        }
    cmd_failed, cmd_passed, ev_unverified, ev_checked = _extract_evidence_flags(evidence)

    command_status = "failed" if cmd_failed else ("passed" if cmd_passed else None)
    if ev_unverified:
        ev_status = "unverified"
    elif ev_checked:
        ev_status = "checked"
    elif evidence:
        ev_status = "untagged"
    else:
        ev_status = "missing"

    if cmd_failed:
        status = "failed"
        verified = False
    elif ev_unverified:
        status = "unverified"
        verified = False
    elif cmd_passed:
        status = "command_passed"
        verified = True
    elif ev_checked:
        status = "evidence_located"
        verified = True
    elif reported_text and not verified_text:
        status = "reported"
        verified = False
    else:
        status = "reported"
        verified = bool(evidence) and not ev_unverified
    return {
        "status": status,
        "verified": verified,
        "evidenceStatus": ev_status,
        "commandStatus": command_status,
    }


def parse_tasks_text(text):
    items = []
    counts = {bucket: 0 for bucket in TASK_STATUS_BUCKETS}
    for _, item in iter_task_rows_with_lines(text):
        bucket = classify_task_status(item["status"])
        counts[bucket] += 1
        items.append(item)
    return items, counts
