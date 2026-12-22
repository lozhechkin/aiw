from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import aiwa_eval  # noqa: E402
from aiwa_eval.harness import EvalHarness, evaluate_oracle, load_suite, redact_secrets  # noqa: E402
from aiwa_eval.prod_eval import compute_prod_eval  # noqa: E402
from aiwa_eval.store import EvalStore  # noqa: E402

CLI = ROOT / "aiworkspace.py"


def _seed_workflows_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE workflows (id TEXT PRIMARY KEY, status TEXT, critic_result_json TEXT, usage_json TEXT);
        CREATE TABLE workflow_steps (
            id TEXT PRIMARY KEY, workflow_id TEXT, kind TEXT, required_capability TEXT,
            assigned_provider TEXT, status TEXT, attempts INTEGER, error TEXT,
            model TEXT, duration_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, usage_confidence TEXT
        );
        """
    )
    conn.execute("INSERT INTO workflows VALUES (?, ?, ?, ?)", ("wf_1", "completed", json.dumps({"verdict": "PASS", "provider": "claude"}), "{}"))
    conn.execute(
        "INSERT INTO workflow_steps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("s1", "wf_1", "implement", "coding", "codex", "completed", 1, "", "codex-cli", 12000, 900, 400, "measured"),
    )
    conn.execute(
        "INSERT INTO workflow_steps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("s2", "wf_1", "research", "research", "local_ollama", "completed", 1, "", "qwen3:14b", 8000, 300, 200, "measured"),
    )
    conn.commit()
    conn.close()


class StandaloneAiwaEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="aiw-eval-test-")
        self.tmp = Path(self.tmp_obj.name)
        self.eval_db = self.tmp / "eval.db"
        self.wf_db = self.tmp / "workflows.db"
        _seed_workflows_db(self.wf_db)

    def tearDown(self) -> None:
        self.tmp_obj.cleanup()

    def test_starter_suite_packaged_and_valid(self) -> None:
        suite = load_suite()
        self.assertGreaterEqual(len(suite["cases"]), 12)
        ev = evaluate_oracle(
            {"oracle": {"json_valid": True, "verdict_expected": "FAIL", "recall_keywords": ["fail-open"]}},
            '{"verdict": "FAIL", "finding": "fail-open bypass"}',
        )
        self.assertTrue(ev["passed"])
        self.assertEqual(ev["score"], 1.0)

    def test_nopayg_confidential_whitespace_redaction_and_antibias_guards(self) -> None:
        def fake_exec(provider: str, prompt: str, timeout_s: int) -> dict:
            return {"ok": True, "output": "VERDICT: FAIL\nfail-open unknown\nWINNER: A", "model": provider, "duration_ms": 25}

        store = EvalStore(self.eval_db)
        harness = EvalHarness(store=store, provider_exec=fake_exec)

        # Malformed non-dict provider entry in finops_snapshot must fail-closed
        res = harness.run_suite(
            providers=["local_ollama", "codex", "claude", "openai_api", "anthropic_payg"],
            budget_mode="all",
            categories=["confidential_local", "critic"],
            finops_snapshot={
                "providers": {
                    "codex": {"surplus_opportunity": True, "no_payg": True},
                    "claude": "malformed-payg",
                }
            },
        )
        self.assertTrue(res["ok"])
        skipped = {s["provider"]: s["reason"] for s in res["skipped_providers"]}
        self.assertEqual(skipped.get("openai_api"), "no_payg_blocked")
        self.assertEqual(skipped.get("anthropic_payg"), "no_payg_blocked")
        self.assertEqual(skipped.get("claude"), "no_payg_blocked")
        conf = [r for r in res["results"] if r["category"] == "confidential_local"]
        self.assertTrue(conf and all(r["provider"] == "local_ollama" for r in conf))

        # Whitespace-padded privacy_class (" confidential ") must STILL stay local_ollama-only
        ws_suite = self.tmp / "ws_suite.json"
        ws_suite.write_text(
            json.dumps(
                {
                    "name": "ws-test",
                    "cases": [
                        {
                            "id": "priv-ws-1",
                            "category": "writing",
                            "privacy_class": " confidential ",
                            "prompt": "Private note",
                            "oracle": {"regex_match": ["VERDICT"]},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_ws = harness.run_suite(
            suite_path=ws_suite,
            providers=["local_ollama", "codex"],
            budget_mode="all",
        )
        self.assertEqual([r["provider"] for r in res_ws["results"]], ["local_ollama"])

        # Full PEM key block redaction
        pem = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcw\n-----END PRIVATE KEY-----"
        self.assertNotIn("MIIEvQIBADAN", redact_secrets(pem))

        # Anti-bias & confidential judge guards + happy path
        with self.assertRaises(ValueError):
            store.record_blind_vote(
                case_id="c1",
                category="writing",
                winner_provider="codex",
                loser_provider="local_ollama",
                judge_provider=" CODEX ",
            )
        with self.assertRaises(PermissionError):
            harness.blind_pairwise_judge(
                case_id="c2",
                category="confidential_local",
                prompt="secret note",
                provider_a="local_ollama",
                output_a="a",
                provider_b="codex",
                output_b="b",
                judge_provider="claude",
                privacy_class="confidential",
            )
        jres = harness.blind_pairwise_judge(
            case_id="c3",
            category="writing",
            prompt="Compare outputs",
            provider_a="local_ollama",
            output_a="alpha",
            provider_b="codex",
            output_b="beta",
            judge_provider="claude",
            seed=42,
        )
        self.assertTrue(jres["ok"])
        self.assertIn(jres["winner"], {"local_ollama", "codex"})
        self.assertEqual(jres["judge_provider"], "claude")

    def test_store_0600_symlink_guard_and_drift_detection(self) -> None:
        store = EvalStore(self.eval_db)
        for ts, sc in [
            ("2026-12-20T01:00:00Z", 0.95),
            ("2026-12-21T01:00:00Z", 0.92),
            ("2026-12-22T01:00:00Z", 0.60),
        ]:
            store.save_run(
                suite_name="starter",
                budget_mode="local-only",
                providers=["local_ollama"],
                results=[
                    {
                        "case_id": "c1",
                        "category": "coding",
                        "provider": "local_ollama",
                        "model": "qwen3:14b",
                        "passed": sc >= 0.7,
                        "score": sc,
                        "duration_ms": 100,
                    }
                ],
                summary={},
                now_iso=ts,
            )
        self.assertEqual(stat.S_IMODE(os.stat(self.eval_db).st_mode), 0o600)
        alerts = store.detect_drift(drop_threshold=0.10)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["severity"], "DRIFT_ALERT")
        with self.assertRaises(ValueError):
            store.detect_drift(drop_threshold=float("nan"))

        # Symlink guard on DB path
        sym = self.tmp / "sym.db"
        sym.symlink_to(self.eval_db)
        with self.assertRaises(OSError):
            EvalStore(sym).list_runs()

    def test_public_tco_registry_examples_parsed_accurately(self) -> None:
        example_reg = ROOT / "modules" / "finops-registry" / "examples" / "subscriptions.example.yaml"
        self.assertTrue(example_reg.is_file())
        prod = compute_prod_eval(workflows_db=self.wf_db, tco_registry=example_reg)
        by_p = {p["provider"]: p for p in prod["providers"]}
        self.assertIn("claude", by_p)
        self.assertGreater(by_p["claude"]["monthly_cost_usd"], 0.0)

    def test_readonly_subcommands_and_dry_run_do_not_create_db(self) -> None:
        ro_db = self.tmp / "never-created" / "eval.db"
        # Dry-run must NOT create eval.db
        r_run = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "eval",
                "run",
                "--eval-db",
                str(ro_db),
                "--providers",
                "local_ollama",
                "--budget",
                "local-only",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        run_data = json.loads(r_run.stdout)
        self.assertTrue(run_data["ok"])
        self.assertEqual(run_data["eligible_providers"], ["local_ollama"])
        self.assertFalse(ro_db.exists())
        self.assertFalse(ro_db.parent.exists())

        # Read-only actions must NOT create eval.db
        for action in ("prod", "drift", "recommend-router", "report"):
            proc = subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "eval",
                    action,
                    "--eval-db",
                    str(ro_db),
                    "--workflows-db",
                    str(self.wf_db),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"], f"action={action} failed: {payload}")
            self.assertFalse(ro_db.exists(), f"read-only action {action} created eval.db!")

    def test_default_provider_exec_sanitizes_env_isolates_agy_cwd_and_validates_finops(self) -> None:
        from unittest import mock
        from aiwa_eval.harness import default_provider_exec

        seen_calls: list[dict] = []

        def fake_run(cmd, **kwargs):
            seen_calls.append({"cmd": cmd, "env": kwargs.get("env"), "cwd": kwargs.get("cwd")})
            exe = Path(cmd[0]).name
            if exe == "agy":
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"response": "ok"}), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        dirty_env = {
            "PATH": "/usr/bin",
            "HOME": "/tmp/home",
            "OPENAI_API_KEY": "sk-paid-key",
            "ANTHROPIC_API_KEY": "sk-ant-paid",
            "GEMINI_API_KEY": "AIza-paid",
            "GOOGLE_API_KEY": "AIza-google",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "GITHUB_TOKEN": "ghp-token",
            "GH_TOKEN": "ghp-token2",
            "AWS_SECRET_ACCESS_KEY": "aws-sec",
            "CUSTOM_SERVICE_API_KEY": "svc-key",
        }
        with mock.patch.dict(os.environ, dirty_env, clear=False), mock.patch("subprocess.run", side_effect=fake_run):
            for prov in ("local_ollama", "codex", "antigravity", "claude"):
                res = default_provider_exec(prov, "hello", 30, which_fn=lambda n: f"/usr/bin/{n}")
                self.assertTrue(res["ok"], f"prov={prov} failed: {res}")

        self.assertEqual(len(seen_calls), 4)
        for call in seen_calls:
            env = call["env"]
            self.assertIsInstance(env, dict)
            for forbidden in (
                "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                "CLAUDE_CODE_USE_BEDROCK", "GITHUB_TOKEN", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY",
                "CUSTOM_SERVICE_API_KEY",
            ):
                self.assertNotIn(forbidden, env)
        # agy runs inside isolated temporary cwd (not user's project directory)
        agy_call = [c for c in seen_calls if Path(c["cmd"][0]).name == "agy"][0]
        self.assertIsNotNone(agy_call["cwd"])
        self.assertIn("aiwa-eval-agy-", str(agy_call["cwd"]))

        # Malformed finops_snapshot fails closed instead of allowing cloud providers under --budget all
        h = EvalHarness(EvalStore(self.tmp / "badfin.db"))
        with self.assertRaises(ValueError):
            h.filter_providers_by_budget(["codex"], budget_mode="all", finops_snapshot={"providers": []})
        # Deduplicates requested providers
        elig, _ = h.filter_providers_by_budget(["local_ollama", "LOCAL_OLLAMA"], budget_mode="local-only")
        self.assertEqual(elig, ["local_ollama"])


if __name__ == "__main__":
    unittest.main()
