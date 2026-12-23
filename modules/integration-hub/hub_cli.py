#!/usr/bin/env python3
"""Portable AIWA Integration Hub CLI (validate, status, sync-agents, mcp)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from hub_mcp import PortableHubMcpServer, check_recursion_depth  # noqa: E402
from hub_registry import (  # noqa: E402
    IntegrationRegistryError,
    load_registry,
    probe_integrations,
    render_agents_block,
    scrub_text,
    update_marked_file,
)

DEFAULT_REGISTRY = _HERE / "integrations.example.yaml"


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aiwa-hub", description="Portable AIWA Integration Hub (zero-secret catalog & read-only MCP)")
    p.add_argument("--registry", default=str(DEFAULT_REGISTRY), help="Path to integrations YAML file")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("validate", help="Validate integrations YAML schema and secret guards")

    s_st = sub.add_parser("status", help="Inspect declared integration CLIs")
    s_st.add_argument("--domain", default="", help="Optional domain filter")
    s_st.add_argument("--live", action="store_true", help="Run declared read-only health_cmd probes")
    s_st.add_argument("--timeout", type=int, default=10, help="Per-probe timeout (2..30s)")

    s_sync = sub.add_parser("sync-agents", help="Render or update marked block in AGENTS.md / CLAUDE.md (dry-run by default)")
    s_sync.add_argument("--target", default="", help="Target Markdown file (omit to print block to stdout)")
    s_sync.add_argument("--apply", action="store_true", help="Apply update to --target file")

    sub.add_parser("mcp", help="Run read-only JSON-RPC 2.0 MCP server over stdio")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    reg_path = Path(args.registry).expanduser()

    try:
        if args.cmd == "mcp":
            next_depth = check_recursion_depth()
            os.environ["AIWA_HUB_MCP_DEPTH"] = str(next_depth)
            server = PortableHubMcpServer(reg_path)
            return server.serve_stdio(sys.stdin, sys.stdout)

        specs, policies = load_registry(reg_path)
        if args.cmd == "validate":
            print(json.dumps({"ok": True, "registry": str(reg_path), "count": len(specs), "domains": sorted({s.domain for s in specs})}, indent=2))
            return 0

        if args.cmd == "status":
            rows = probe_integrations(specs, domain=args.domain, live=bool(args.live), timeout=args.timeout)
            ok = bool(rows) and all(r["status"] in ("available", "ok") for r in rows)
            print(json.dumps({"ok": ok, "live": bool(args.live), "count": len(rows), "integrations": rows}, indent=2))
            return 0

        block = render_agents_block(specs, policies)
        if not args.target:
            sys.stdout.write(block)
            return 0
        res = update_marked_file(Path(args.target).expanduser(), block, apply=bool(args.apply))
        print(json.dumps({"ok": True, **res}, indent=2))
        return 0
    except (IntegrationRegistryError, PermissionError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": scrub_text(str(exc), 240)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
