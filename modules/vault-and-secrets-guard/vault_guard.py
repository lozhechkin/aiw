#!/usr/bin/env python3
"""AIWA Vault & Secrets Guard CLI (zero-dependency Python 3.9+ stdlib + optional `age`).

Subcommands:
  secrets-audit  Strictly read-only host .env/key permissions, duplicate fingerprint & Git-leak audit.
  search-stage   Build a fail-closed sanitized Markdown mirror for local search / MCP / RAG.
  vault          Zero-custom-crypto `age` encrypted vault (encrypt, render-env, index, check-expiry).
  demo           Run a 100% offline end-to-end demo on synthetic temp fixtures (no age binary required).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile

MODULE_DIR = Path(__file__).resolve().parent
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

from guard.auditor import audit_secrets, render_audit_text  # noqa: E402
from guard.search_stage import stage_sanitized_search_mirror  # noqa: E402
from guard.vault import (  # noqa: E402
    build_secret_free_index,
    check_index_expiry,
    encrypt_vault,
    render_env_from_vault,
    render_expiry_text,
    validate_vault_payload,
)

EXAMPLES_DIR = MODULE_DIR / "examples"


def _parse_today(raw: str | None) -> datetime.date | None:
    if not raw:
        return datetime.date.today()
    return datetime.date.fromisoformat(raw)


def _cmd_secrets_audit(args: argparse.Namespace) -> int:
    report = audit_secrets(roots=args.root, git_repos=args.git_repo)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(render_audit_text(report))
    return 0 if report["ok"] or not args.strict else 1


def _cmd_search_stage(args: argparse.Namespace) -> int:
    try:
        res = stage_sanitized_search_mirror(
            args.source,
            args.target,
            max_sensitivity=args.max_sensitivity,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR: search-stage failed ({exc})", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(res, indent=2))
    else:
        mode = "DRY-RUN" if res["dry_run"] else "STAGED"
        print(
            f"OK [{mode}]: copied={res['copied']} skipped_sensitivity={res['skipped_sensitivity']} "
            f"stripped_access={res['stripped_access_files']} redacted_inline={res['redacted_inline_secrets']}"
        )
    return 0


def _cmd_vault(args: argparse.Namespace) -> int:
    try:
        today = _parse_today(getattr(args, "today", None))
        if args.vault_cmd == "index":
            data = json.loads(args.input.read_text(encoding="utf-8"))
            problems = validate_vault_payload(data)
            if problems:
                for p in problems:
                    print(p, file=sys.stderr)
                return 1
            idx = build_secret_free_index(data, today=today)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(idx, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(idx, indent=2))
            return 0
        if args.vault_cmd == "encrypt":
            res = encrypt_vault(
                args.input,
                args.vault,
                args.recipients,
                args.index,
                age_bin=args.age_bin,
                today=today,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.vault_cmd == "check-expiry":
            rep = check_index_expiry(args.index, warn_days=args.warn_days, today=today)
            if args.as_json:
                print(json.dumps(rep, indent=2))
            else:
                print(render_expiry_text(rep))
            return 0 if rep["ok"] or not args.strict else 1
        if args.vault_cmd == "render-env":
            res = render_env_from_vault(
                args.vault,
                args.identity,
                args.output,
                target=args.target,
                age_bin=args.age_bin,
            )
            print(json.dumps(res, indent=2))
            return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: vault {args.vault_cmd} failed ({exc})", file=sys.stderr)
        return 2
    return 2


def _cmd_demo(args: argparse.Namespace) -> int:
    demo_today = datetime.date(2026, 12, 21)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 1. Synthetic host .env files (one with loose 0644 permissions + one duplicate value)
        host_dir = root / "host-configs"
        host_dir.mkdir()
        env_a = host_dir / "service-a.env"
        env_b = host_dir / "service-b.env"
        env_a.write_text("SAMPLE_API_TOKEN=example_demo_shared_value_001\n", encoding="utf-8")
        env_b.write_text("SAMPLE_API_TOKEN=example_demo_shared_value_001\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(env_a, 0o644)
            os.chmod(env_b, 0o600)
        audit_rep = audit_secrets([host_dir])

        # 2. Sanitized search-stage mirror over bundled synthetic wiki
        mirror_dir = root / "search-mirror"
        stage_rep = stage_sanitized_search_mirror(
            EXAMPLES_DIR / "sample-wiki",
            mirror_dir,
            max_sensitivity="personal",
            dry_run=False,
        )

        # 3. Secret-free vault metadata index over bundled synthetic vault schema
        vault_data = json.loads((EXAMPLES_DIR / "vault-plaintext.example.json").read_text(encoding="utf-8"))
        index_rep = build_secret_free_index(vault_data, today=demo_today)

    combined = {
        "schema": "aiwa-vault-guard-demo-v1",
        "secrets_audit": audit_rep,
        "search_stage": stage_rep,
        "vault_index": index_rep,
    }
    if args.as_json:
        print(json.dumps(combined, indent=2))
    else:
        print("=== 1. Read-Only Secrets Audit ===")
        print(render_audit_text(audit_rep))
        print("\n=== 2. Sanitized Markdown Search Staging ===")
        print(
            f"Copied: {stage_rep['copied']} | Skipped (confidential/secret): {stage_rep['skipped_sensitivity']} | "
            f"Stripped access: blocks: {stage_rep['stripped_access_files']} | "
            f"Redacted inline tokens: {stage_rep['redacted_inline_secrets']}"
        )
        print("\n=== 3. Secret-Free Vault Metadata Index (Zero Secret Values) ===")
        print(
            f"Entries: {index_rep['entry_count']} | Expired: {index_rep['expired_count']} | "
            f"Expiring <=30d: {index_rep['expiring_30d_count']} | secret_values_included={index_rep['secret_values_included']}"
        )
        for row in index_rep["entries"]:
            scopes_txt = f" scopes=[{', '.join(row['scopes'])}]" if row.get("scopes") else ""
            renew_txt = f" renew={row['renew_url']}" if row.get("renew_url") else ""
            print(
                f"  - {row['env_var']} ({row['provider']}): status={row['rotation_status']} "
                f"expires={row['expires_at'] or 'none'}{scopes_txt}{renew_txt} {row['fingerprint']}"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIWA Vault & Secrets Guard")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_aud = sub.add_parser("secrets-audit", help="Read-only host .env/key permissions & Git-leak audit")
    p_aud.add_argument("--root", type=Path, action="append", required=True, help="Directory to scan read-only")
    p_aud.add_argument("--git-repo", type=Path, action="append", default=[], help="Git repo to inspect via ls-files")
    p_aud.add_argument("--strict", action="store_true", help="Exit 1 if warnings or critical findings exist")
    p_aud.add_argument("--json", action="store_true", dest="as_json")

    p_stg = sub.add_parser("search-stage", help="Build a fail-closed sanitized Markdown mirror for local search")
    p_stg.add_argument("--source", type=Path, required=True)
    p_stg.add_argument("--target", type=Path, required=True)
    p_stg.add_argument("--max-sensitivity", choices=("public", "personal"), default="personal")
    p_stg.add_argument("--dry-run", action="store_true")
    p_stg.add_argument("--json", action="store_true", dest="as_json")

    p_v = sub.add_parser("vault", help="Zero-custom-crypto age encrypted vault & secret-free index")
    vsub = p_v.add_subparsers(dest="vault_cmd", required=True)

    p_vi = vsub.add_parser("index", help="Generate secret-free vault-index.json from vault JSON")
    p_vi.add_argument("--input", type=Path, required=True)
    p_vi.add_argument("--out", type=Path)
    p_vi.add_argument("--today", help="Override reference date (YYYY-MM-DD)")

    p_ve = vsub.add_parser("encrypt", help="Encrypt vault JSON via `age` and export secret-free index")
    p_ve.add_argument("--input", type=Path, required=True)
    p_ve.add_argument("--vault", type=Path, required=True)
    p_ve.add_argument("--recipients", type=Path, required=True)
    p_ve.add_argument("--index", type=Path)
    p_ve.add_argument("--age-bin", default="age")
    p_ve.add_argument("--today", help="Override reference date (YYYY-MM-DD)")

    p_vr = vsub.add_parser("render-env", help="Decrypt vault via `age` and render 0600 .env outside Git/sync")
    p_vr.add_argument("--vault", type=Path, required=True)
    p_vr.add_argument("--identity", type=Path, required=True)
    p_vr.add_argument("--output", type=Path, required=True)
    p_vr.add_argument("--target", default="default")
    p_vr.add_argument("--age-bin", default="age")

    p_vc = vsub.add_parser("check-expiry", help="Read-only expiry check & renewal cards over secret-free vault-index.json")
    p_vc.add_argument("--index", type=Path, required=True)
    p_vc.add_argument("--warn-days", type=int, default=14, help="Warn when days_until_expiry <= N (default: 14)")
    p_vc.add_argument("--today", help="Override reference date (YYYY-MM-DD)")
    p_vc.add_argument("--strict", action="store_true", help="Exit 1 if any entry is expired or expiring within warn-days")
    p_vc.add_argument("--json", action="store_true", dest="as_json")

    p_demo = sub.add_parser("demo", help="Run 100%% offline end-to-end demo on synthetic fixtures")
    p_demo.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    if args.cmd == "secrets-audit":
        return _cmd_secrets_audit(args)
    if args.cmd == "search-stage":
        return _cmd_search_stage(args)
    if args.cmd == "vault":
        return _cmd_vault(args)
    return _cmd_demo(args)


if __name__ == "__main__":
    raise SystemExit(main())
