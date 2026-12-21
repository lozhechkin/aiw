"""Synthetic router file used to demonstrate read-only fact-checking."""

from __future__ import annotations


def select_route(task_kind: str) -> str:
    return "local" if task_kind == "routine" else "cloud"
