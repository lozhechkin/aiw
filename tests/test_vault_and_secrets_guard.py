from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD_DIR = REPO_ROOT / "modules" / "vault-and-secrets-guard"
CLI = GUARD_DIR / "vault_guard.py"
EXAMPLES = GUARD_DIR / "examples"

sys.path.insert(0, str(GUARD_DIR))
from guard.auditor import audit_secrets  # noqa: E402
from guard.search_stage import MARKER_FILENAME, stage_sanitized_search_mirror  # noqa: E402
from guard.vault import (  # noqa: E402
    build_secret_free_index,
    check_index_expiry,
    encrypt_vault,
    render_env_from_vault,
    validate_vault_payload,
)


def _make_mock_age_script(directory: Path) -> Path:
    """Create a portable executable mock `age` binary for offline roundtrip tests."""
    script = directory / "mock_age.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import base64, sys\n"
        "args = sys.argv[1:]\n"
        "if '--encrypt' in args:\n"
        "    data = sys.stdin.buffer.read()\n"
        "    sys.stdout.buffer.write(b'MOCK_AGE_V1:' + base64.b64encode(data))\n"
        "elif '--decrypt' in args:\n"
        "    raw = open(args[-1], 'rb').read()\n"
        "    assert raw.startswith(b'MOCK_AGE_V1:')\n"
        "    sys.stdout.buffer.write(base64.b64decode(raw[len(b'MOCK_AGE_V1:'):]))\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    return script


class VaultAndSecretsGuardTests(unittest.TestCase):
    def test_read_only_secrets_audit_permissions_duplicates_and_git_leaks(self) -> None:
        secret_val = "UNIT_TEST_SECRET_VALUE_999888777"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "configs"
            cfg.mkdir()
            env1 = cfg / "app1.env"
            env2 = cfg / "app2.env"
            tmpl = cfg / ".env.example"
            env1.write_text(f"MY_API_TOKEN={secret_val}\n", encoding="utf-8")
            env2.write_text(f"OTHER_TOKEN={secret_val}\n", encoding="utf-8")
            tmpl.write_text("MY_API_TOKEN=placeholder\n", encoding="utf-8")
            if os.name != "nt":
                os.chmod(env1, 0o644)
                os.chmod(env2, 0o600)
                os.chmod(tmpl, 0o644)

            # Create a real temp Git repo tracking a .env file
            repo = root / "sample-repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            tracked_env = repo / ".env"
            tracked_env.write_text("DB_PASSWORD=temp_test_val\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", ".env"], check=True)

            report = audit_secrets([cfg], git_repos=[repo])
            self.assertTrue(report["read_only"])
            self.assertEqual(report["checked_secret_files"], 2)  # .env.example ignored
            self.assertEqual(len(report["duplicate_secrets"]), 1)
            self.assertEqual(len(report["git_tracked_secrets"]), 1)
            self.assertEqual(report["git_tracked_secrets"][0]["path"], ".env")
            if os.name != "nt":
                self.assertEqual(len(report["permission_warnings"]), 1)
                self.assertEqual(report["permission_warnings"][0]["current_mode"], "0644")

            # Strict zero-secret-value invariant in output
            serialized = json.dumps(report)
            self.assertNotIn(secret_val, serialized)
            self.assertNotIn("temp_test_val", serialized)

    def test_search_stage_fail_closed_strips_access_and_redacts_inline_secrets(self) -> None:
        # Construct realistic test token & PEM header dynamically to avoid static scanner false positives
        fake_gh_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
        fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nMIIE_SYNTHETIC_BODY\n-----END " + "PRIVATE KEY-----"

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "wiki"
            dst = root / "mirror"
            src.mkdir()

            (src / "public.md").write_text(
                "---\nsensitivity: public\n---\nClean public text.\n",
                encoding="utf-8",
            )
            (src / "personal.md").write_text(
                "---\n"
                "sensitivity: personal\n"
                "access:\n"
                "  user: alice\n"
                "  code: 9876-PRIVATE-PIN\n"
                "---\n"
                f"Notes with accidental token {fake_gh_tok}\n\n{fake_pem}\n",
                encoding="utf-8",
            )
            (src / "confidential.md").write_text(
                "---\nsensitivity: confidential\n---\nMust be skipped.\n",
                encoding="utf-8",
            )
            (src / "unknown-tier.md").write_text(
                "---\nsensitivity: top-secret-custom\n---\nMust fail closed.\n",
                encoding="utf-8",
            )

            # Dry-run writes nothing
            dry = stage_sanitized_search_mirror(src, dst, max_sensitivity="personal", dry_run=True)
            self.assertFalse(dst.exists())
            self.assertEqual(dry["copied"], 2)
            self.assertEqual(dry["skipped_sensitivity"], 2)
            self.assertEqual(dry["stripped_access_files"], 1)
            self.assertEqual(dry["redacted_inline_secrets"], 2)

            # Real staging writes sanitized mirror + marker
            res = stage_sanitized_search_mirror(src, dst, max_sensitivity="personal", dry_run=False)
            self.assertEqual(res["copied"], 2)
            self.assertTrue((dst / MARKER_FILENAME).is_file())
            self.assertTrue((dst / "public.md").is_file())
            self.assertFalse((dst / "confidential.md").exists())
            self.assertFalse((dst / "unknown-tier.md").exists())

            staged_personal = (dst / "personal.md").read_text(encoding="utf-8")
            self.assertNotIn("9876-PRIVATE-PIN", staged_personal)
            self.assertNotIn("access:", staged_personal)
            self.assertNotIn(fake_gh_tok, staged_personal)
            self.assertNotIn("MIIE_SYNTHETIC_BODY", staged_personal)
            self.assertIn("[REDACTED_SECRET]", staged_personal)
            self.assertIn("[REDACTED_PRIVATE_KEY]", staged_personal)

            # Safety guard: refuse to write into a non-empty un-marked directory
            unmarked = root / "user-docs"
            unmarked.mkdir()
            (unmarked / "important.txt").write_text("keep me", encoding="utf-8")
            with self.assertRaises(ValueError):
                stage_sanitized_search_mirror(src, unmarked)

    def test_age_vault_encrypt_index_render_env_and_git_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock_age = _make_mock_age_script(root)
            recipients = root / "recipients.txt"
            identity = root / "identity.txt"
            recipients.write_text("age1syntheticrecipient\n", encoding="utf-8")
            identity.write_text("AGE-SECRET-KEY-SYNTHETIC\n", encoding="utf-8")

            vault_age = root / "vault.age"
            index_json = root / "vault-index.json"
            enc = encrypt_vault(
                EXAMPLES / "vault-plaintext.example.json",
                vault_age,
                recipients,
                index_json,
                age_bin=str(mock_age),
                today=datetime.date(2026, 12, 21),
            )
            self.assertEqual(enc["entry_count"], 3)
            self.assertEqual(enc["expired_count"], 1)
            self.assertEqual(enc["expiring_30d_count"], 1)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.lstat(vault_age).st_mode), 0o600)

            # Secret-free index must NEVER contain plaintext secret values
            idx_text = index_json.read_text(encoding="utf-8")
            self.assertNotIn("EXAMPLE_SYNTHETIC_VALUE_ALPHA_001", idx_text)
            self.assertNotIn("EXAMPLE_SYNTHETIC_VALUE_BETA_002", idx_text)
            idx_obj = json.loads(idx_text)
            self.assertFalse(idx_obj["secret_values_included"])

            # Render .env cleanly outside Git/sync
            out_env = root / "rendered" / "workstation.env"
            rendered = render_env_from_vault(
                vault_age,
                identity,
                out_env,
                target="workstation",
                age_bin=str(mock_age),
            )
            self.assertEqual(rendered["rendered_count"], 2)
            self.assertEqual(rendered["rendered_vars"], ["DEMO_LLM_API_KEY", "DEMO_DEPLOY_TOKEN"])
            self.assertNotIn("EXAMPLE_SYNTHETIC_VALUE_ALPHA_001", json.dumps(rendered))
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.lstat(out_env).st_mode), 0o600)
            env_text = out_env.read_text(encoding="utf-8")
            self.assertIn('DEMO_LLM_API_KEY="EXAMPLE_SYNTHETIC_VALUE_ALPHA_001"', env_text)
            self.assertNotIn("DEMO_LEGACY_WEBHOOK", env_text)

            # Refuse to write .env inside a Git repository
            git_repo = root / "repo"
            git_repo.mkdir()
            (git_repo / ".git").mkdir()
            with self.assertRaises(ValueError):
                render_env_from_vault(vault_age, identity, git_repo / ".env", age_bin=str(mock_age))

            # Refuse to write .env inside a cloud-synced directory
            synced = root / "GoogleDrive" / "AIWorkspace"
            synced.mkdir(parents=True)
            with self.assertRaises(ValueError):
                render_env_from_vault(vault_age, identity, synced / ".env", age_bin=str(mock_age))

    def test_cli_demo_executes_offline_without_age_binary(self) -> None:
        res = subprocess.run(
            [sys.executable, str(CLI), "demo", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        parsed = json.loads(res.stdout)
        self.assertEqual(parsed["schema"], "aiwa-vault-guard-demo-v1")
        self.assertEqual(parsed["secrets_audit"]["checked_secret_files"], 2)
        self.assertEqual(parsed["search_stage"]["copied"], 2)
        self.assertEqual(parsed["search_stage"]["skipped_sensitivity"], 1)
        self.assertFalse(parsed["vault_index"]["secret_values_included"])
        self.assertNotIn("EXAMPLE_SYNTHETIC_VALUE_ALPHA_001", res.stdout)
        self.assertNotIn("example_demo_shared_value_001", res.stdout)

    def test_vault_index_renewal_metadata_and_check_expiry_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            index_path = root / "vault-index.json"
            raw = json.loads((EXAMPLES / "vault-plaintext.example.json").read_text(encoding="utf-8"))
            idx = build_secret_free_index(raw, today=datetime.date(2026, 12, 21))
            index_path.write_text(json.dumps(idx, indent=2), encoding="utf-8")

            # Verify secret-free renewal metadata propagated
            by_id = {e["id"]: e for e in idx["entries"]}
            self.assertEqual(by_id["demo-expiring-token"]["owner_hub"], "deploy-hub")
            self.assertEqual(by_id["demo-expiring-token"]["scopes"], ["pages:edit", "workers:write"])
            self.assertEqual(
                by_id["demo-expiring-token"]["renew_url"],
                "https://example.com/profile/api-tokens",
            )
            self.assertEqual(by_id["demo-expiring-token"]["auth_mode"], "static_token")

            # Check-expiry with warn_days=14 on 2026-12-21: 1 expired (Dec 1), 0 expiring<=14d (Jan 5 is 15d away)
            rep14 = check_index_expiry(index_path, warn_days=14, today=datetime.date(2026, 12, 21))
            self.assertTrue(rep14["read_only"])
            self.assertFalse(rep14["secret_values_included"])
            self.assertEqual(rep14["expired_count"], 1)
            self.assertEqual(rep14["expiring_soon_count"], 0)
            self.assertFalse(rep14["ok"])

            # Check-expiry CLI with warn_days=20 + --strict catches both expired and expiring_soon and exits 1
            cli_res = subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "vault",
                    "check-expiry",
                    "--index",
                    str(index_path),
                    "--warn-days",
                    "20",
                    "--today",
                    "2026-12-21",
                    "--strict",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cli_res.returncode, 1, cli_res.stderr)
            parsed = json.loads(cli_res.stdout)
            self.assertEqual(parsed["expired_count"], 1)
            self.assertEqual(parsed["expiring_soon_count"], 1)
            self.assertEqual(len(parsed["renewal_cards"]), 2)
            self.assertEqual(parsed["renewal_cards"][1]["renew_url"], "https://example.com/profile/api-tokens")
            self.assertNotIn("EXAMPLE_SYNTHETIC_VALUE", cli_res.stdout)

            # Fail-closed validation: reject http://, query params, and embedded credentials in renew_url
            for bad_url in (
                "http://example.com/tokens",
                "https://example.com/tokens?secret=123",
                "https://user:pass@example.com/tokens",
            ):
                bad = json.loads(json.dumps(raw))
                bad["entries"][0]["renew_url"] = bad_url
                probs = validate_vault_payload(bad)
                self.assertTrue(any("renew_url" in p for p in probs), f"Expected renew_url error for {bad_url}")

            # Fail-closed check-expiry: refuse any index file containing a plaintext 'value' field
            poisoned = root / "poisoned-index.json"
            bad_idx = json.loads(json.dumps(idx))
            bad_idx["entries"][0]["value"] = "SHOULD_NEVER_BE_HERE"
            poisoned.write_text(json.dumps(bad_idx), encoding="utf-8")
            with self.assertRaises(ValueError):
                check_index_expiry(poisoned)


if __name__ == "__main__":
    unittest.main()
