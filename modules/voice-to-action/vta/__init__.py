"""AIWA Module: Voice to Action (v1 Beta).

Zero-dependency Python 3.9+ stdlib pipeline:
- Immutable 0600 append-only transcript ledger with SHA-256 & secret scrubbing
- Pluggable local STT and optional LLM JSON extractor hooks
- Autonomy A/B/C triage (decisions, tasks, open questions, owner forks)
- Bounded read-only workspace fact-checker (verified | mismatch | conflict | unverified)
- Dry-run-by-default idempotent TASKS.md & HANDOFF.md updater + closed-loop digest
"""

from __future__ import annotations

__all__ = ["ledger", "triage", "factcheck", "writer"]
