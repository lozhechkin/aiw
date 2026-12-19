#!/usr/bin/env python3
"""Auditable AI pricing/limit registry validator and TCO rollup CLI for AIWA.

Pure Python 3.9+ standard library (zero external dependencies, offline-only).

Subcommands:
  check [path] [--today YYYY-MM-DD]
      Validate a source-cited limits/pricing registry YAML file. Every active
      numeric entry must have an https:// source, non-future checked date, unit,
      verbatim quote containing the exact figure in a price/limit position,
      column disambiguation for multi-column tables, and non-expired valid_until.

  tco [path] [--json]
      Summarize monthly and annualized AI infrastructure & subscription TCO from
      a declarative YAML registry.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any


MODULE_DIR = Path(__file__).resolve().parent
DEFAULT_LIMITS_PATH = MODULE_DIR / "limits-registry.example.yaml"
DEFAULT_TCO_PATH = MODULE_DIR / "tco-registry.example.yaml"
MAX_FILE_BYTES = 2 * 1024 * 1024

KINDS = ("api-price", "subscription-price", "subscription-limit")
STATUSES = ("pending", "expired")
REQUIRED = ("id", "provider", "kind", "item", "source", "checked")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NUMBER_RE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d])")
NUM = r"(\d+(?:\.\d+)?)"
DOLLAR_RE = re.compile(r"\$\s?" + NUM + r"(?![\d])")
UNIT_RE = re.compile(r"(?<![\d.])" + NUM + r"\s*(?:x\b|%|/\s*MTok|/\s*month)")
CELL_RE = re.compile(r"^\$?\s?" + NUM + r"(?:\s*/\s*MTok)?$")
_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:[ ]+(.*))?$")


class RegistryParseError(ValueError):
    """Raised when a registry YAML file is malformed."""


def _check_regular_file(path: Path) -> None:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"refusing symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular file: {path}")
    if st.st_size > MAX_FILE_BYTES:
        raise ValueError(f"file exceeds {MAX_FILE_BYTES} bytes: {path}")


def _parse_scalar(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return ""
    if raw[0] in "\"'":
        quote = raw[0]
        end = raw.find(quote, 1)
        if end == -1:
            raise RegistryParseError(f"unclosed quote: {raw}")
        return raw[1:end]
    cut = raw.find(" #")
    if cut != -1:
        raw = raw[:cut]
    return raw.strip()


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse a clean subset of YAML (mappings, lists, scalars) without PyYAML."""
    lines: list[list[Any]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("\ufeff"):
            raw = raw[1:]
        head = raw[: len(raw) - len(raw.lstrip())]
        if "\t" in head:
            raise RegistryParseError(f"line {number}: tabs are not allowed")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append([number, len(raw) - len(raw.lstrip(" ")), stripped])

    state = {"i": 0}

    def at_end() -> bool:
        return state["i"] >= len(lines)

    def is_item(content: str) -> bool:
        return content == "-" or content.startswith("- ")

    def parse_block(indent: int) -> Any:
        return parse_list(indent) if is_item(lines[state["i"]][2]) else parse_map(indent)

    def parse_map(indent: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while not at_end():
            number, ind, content = lines[state["i"]]
            if ind < indent or (ind == indent and is_item(content)):
                break
            if ind > indent:
                raise RegistryParseError(f"line {number}: unexpected indentation")
            match = _KEY_RE.match(content)
            if not match:
                raise RegistryParseError(f"line {number}: expected 'key: value'")
            key, rest = match.group(1), match.group(2)
            state["i"] += 1
            rest = "" if rest is None else rest.strip()
            if rest == "" or rest.startswith("#"):
                if not at_end() and lines[state["i"]][1] > indent:
                    result[key] = parse_block(lines[state["i"]][1])
                elif not at_end() and lines[state["i"]][1] == indent and is_item(lines[state["i"]][2]):
                    result[key] = parse_list(indent)
                else:
                    result[key] = ""
            else:
                result[key] = _parse_scalar(rest)
        return result

    def parse_list(indent: int) -> list[Any]:
        result: list[Any] = []
        while not at_end():
            number, ind, content = lines[state["i"]]
            if ind != indent or not is_item(content):
                break
            after = content[1:]
            rest = after.lstrip(" ")
            if rest == "" or rest.startswith("#"):
                state["i"] += 1
                if not at_end() and lines[state["i"]][1] > indent:
                    result.append(parse_block(lines[state["i"]][1]))
                else:
                    result.append("")
            elif _KEY_RE.match(rest):
                inner = indent + 1 + (len(after) - len(rest))
                lines[state["i"]] = [number, inner, rest]
                result.append(parse_map(inner))
            else:
                state["i"] += 1
                result.append(_parse_scalar(rest))
        return result

    if at_end():
        return {}
    data = parse_block(lines[0][1])
    if not at_end():
        raise RegistryParseError(f"line {lines[state['i']][0]}: trailing unexpected indentation")
    if not isinstance(data, dict):
        raise RegistryParseError("root must be a mapping")
    return data


def parse_date(text: Any) -> datetime.date | None:
    if not isinstance(text, str) or not DATE_RE.match(text):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def numbers(text: str | None) -> set[str]:
    return set(NUMBER_RE.findall(text or ""))


def price_tokens(quote: str) -> set[str]:
    tokens = set(DOLLAR_RE.findall(quote)) | set(UNIT_RE.findall(quote))
    for cell in quote.split("|")[1:]:
        match = CELL_RE.match(cell.strip())
        if match:
            tokens.add(match.group(1))
    return tokens


def price_cells(quote: str) -> list[str]:
    return [cell for cell in quote.split("|")[1:] if CELL_RE.match(cell.strip())]


def column_tokens(quote: str, column: int) -> set[str] | None:
    cells = quote.split("|")[1:]
    if not 1 <= column <= len(cells):
        return None
    match = CELL_RE.match(cells[column - 1].strip())
    return {match.group(1)} if match else set()


def base_item(item: str) -> str:
    return re.sub(r"\s*\([^()]*\)\s*$", "", item).strip()


def _check_numbers(label: str, entry: dict[str, Any], value: str, quote: str, problems: list[str]) -> None:
    wanted = numbers(value)
    if not wanted:
        return
    column = entry.get("column")
    if entry.get("kind") not in ("api-price", "subscription-price"):
        missing = sorted(wanted - numbers(quote))
        if missing:
            problems.append(f"{label}: value numbers ({', '.join(missing)}) not found in quote")
        return
    if column not in (None, ""):
        if not str(column).isdigit():
            problems.append(f"{label}: column must be a positive integer")
            return
        found = column_tokens(quote, int(column))
        if found is None:
            problems.append(f"{label}: column {column} out of quote table bounds")
            return
        available, where = found, f"in column {column}"
    else:
        available, where = price_tokens(quote), "in a price position"
    missing = sorted(wanted - available)
    if missing:
        problems.append(f"{label}: value numbers ({', '.join(missing)}) not found in quote {where}")


def check_entries(data: Any, today: datetime.date) -> list[str]:
    """Validate registry structure and source citations; empty list means valid."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["root: expected mapping"]
    for key in ("version", "currency_note", "entries"):
        if not data.get(key):
            problems.append(f"top-level: missing {key}")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        problems.append("entries: expected non-empty list")
        return problems

    seen: set[str] = set()
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            problems.append(f"entry {index}: expected mapping")
            continue
        ident = str(entry.get("id") or "")
        label = ident or f"entry {index}"
        for key in REQUIRED:
            if not entry.get(key) and not (key == "source" and entry.get("status") == "pending"):
                problems.append(f"{label}: missing required field '{key}'")
        if ident:
            if ident in seen:
                problems.append(f"{label}: duplicate id")
            seen.add(ident)
        if entry.get("kind") and entry["kind"] not in KINDS:
            problems.append(f"{label}: invalid kind '{entry['kind']}'")
        status = entry.get("status")
        if status and status not in STATUSES:
            problems.append(f"{label}: invalid status '{status}'")
        value = str(entry.get("value") or "")
        checked = entry.get("checked")
        if checked and parse_date(checked) is None:
            problems.append(f"{label}: checked must be YYYY-MM-DD")
        elif checked and parse_date(checked) > today:
            problems.append(f"{label}: checked date is in the future")

        if status == "pending":
            if value:
                problems.append(f"{label}: pending entry must not carry value")
            if entry.get("source") and not str(entry["source"]).startswith("https://"):
                problems.append(f"{label}: source must start with https://")
        elif value:
            if not str(entry.get("source") or "").startswith("https://"):
                problems.append(f"{label}: source must start with https://")
            quote = str(entry.get("quote") or "")
            if not str(entry.get("unit") or "").strip():
                problems.append(f"{label}: empty unit")
            if not quote.strip():
                problems.append(f"{label}: empty quote")
            else:
                if len(price_cells(quote)) >= 2 and entry.get("column") in (None, ""):
                    problems.append(f"{label}: multiple price cells in quote; column is required")
                _check_numbers(label, entry, value, quote, problems)
                if " ... " in quote and not str(entry.get("note") or "").strip():
                    problems.append(f"{label}: elided quote (' ... ') requires note")
                item = str(entry.get("item") or "")
                if (
                    entry.get("kind") == "api-price"
                    and base_item(item).lower() not in quote.lower()
                    and not str(entry.get("section") or "").strip()
                    and "%" not in str(entry.get("unit") or "")
                ):
                    problems.append(f"{label}: quote omits item name; section is required")
        else:
            problems.append(f"{label}: missing value (use status: pending if unverified)")

        dates: dict[str, datetime.date | None] = {}
        for key in ("valid_from", "valid_until"):
            if entry.get(key):
                dates[key] = parse_date(entry[key])
                if dates[key] is None:
                    problems.append(f"{label}: {key} must be YYYY-MM-DD")
        if len(dates) == 2 and None not in dates.values() and dates["valid_from"] > dates["valid_until"]:  # type: ignore[operator]
            problems.append(f"{label}: valid_from is after valid_until")
        if status == "expired":
            if not entry.get("valid_until"):
                problems.append(f"{label}: expired entry requires valid_until")
            elif dates.get("valid_until") is not None and dates["valid_until"] >= today:  # type: ignore[operator]
                problems.append(f"{label}: status is expired but valid_until {entry['valid_until']} has not passed")
        elif dates.get("valid_until") is not None and dates["valid_until"] < today:  # type: ignore[operator]
            problems.append(f"{label}: valid_until {entry['valid_until']} has passed; re-verify price or mark expired")
    return problems


def summarize_tco(data: dict[str, Any]) -> dict[str, Any]:
    """Compute monthly and annualized spend rollup from a TCO registry YAML."""
    items = data.get("subscriptions")
    if not isinstance(items, list):
        raise ValueError("tco registry must contain a 'subscriptions' list")
    rows: list[dict[str, Any]] = []
    total_monthly = 0.0
    by_category: dict[str, float] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "active").strip().lower()
        if status != "active":
            continue
        name = str(entry.get("name") or entry.get("id") or "unnamed")
        category = str(entry.get("category") or "other").strip().lower()
        cadence = str(entry.get("cadence") or "monthly").strip().lower()
        raw_cost = float(entry.get("cost_usd") or 0.0)
        if raw_cost < 0:
            raise ValueError(f"{name}: cost_usd must be >= 0")
        monthly = raw_cost / 12.0 if cadence == "annual" else raw_cost
        monthly = round(monthly, 2)
        total_monthly += monthly
        by_category[category] = round(by_category.get(category, 0.0) + monthly, 2)
        rows.append(
            {
                "id": str(entry.get("id") or name),
                "name": name,
                "category": category,
                "cadence": cadence,
                "monthly_usd": monthly,
                "annual_usd": round(monthly * 12.0, 2),
            }
        )
    total_monthly = round(total_monthly, 2)
    return {
        "currency": str(data.get("currency") or "USD"),
        "active_count": len(rows),
        "monthly_total_usd": total_monthly,
        "annual_total_usd": round(total_monthly * 12.0, 2),
        "by_category_monthly_usd": dict(sorted(by_category.items())),
        "items": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIWA FinOps pricing registry validator & TCO summary")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Validate a source-cited limits/pricing registry YAML")
    p_check.add_argument("path", nargs="?", type=Path, default=DEFAULT_LIMITS_PATH)
    p_check.add_argument("--today", help="Override today's date (YYYY-MM-DD) for deterministic checks")

    p_tco = sub.add_parser("tco", help="Compute monthly & annual TCO summary from a subscriptions YAML")
    p_tco.add_argument("path", nargs="?", type=Path, default=DEFAULT_TCO_PATH)
    p_tco.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    if args.cmd == "check":
        today = parse_date(args.today) if args.today else datetime.date.today()
        if today is None:
            print("ERROR: --today must be YYYY-MM-DD", file=sys.stderr)
            return 2
        try:
            _check_regular_file(args.path)
            data = parse_simple_yaml(args.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"ERROR: could not read registry ({exc})", file=sys.stderr)
            return 2
        problems = check_entries(data, today)
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            return 1
        entries = data["entries"]
        pending = sum(1 for e in entries if e.get("status") == "pending")
        print(f"OK: {len(entries)} entries validated ({pending} pending)")
        return 0

    try:
        _check_regular_file(args.path)
        data = parse_simple_yaml(args.path.read_text(encoding="utf-8"))
        summary = summarize_tco(data)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"ERROR: could not compute TCO ({exc})", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"Active items: {summary['active_count']} | "
            f"Monthly: ${summary['monthly_total_usd']:.2f} {summary['currency']} | "
            f"Annual: ${summary['annual_total_usd']:.2f} {summary['currency']}"
        )
        for cat, amount in summary["by_category_monthly_usd"].items():
            print(f"  - {cat}: ${amount:.2f}/mo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
