"""Offline unit tests for modules/dynamic-workflows."""

from __future__ import annotations

import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
WF_DIR = REPO_ROOT / "modules" / "dynamic-workflows"
if str(WF_DIR) not in sys.path:
    sys.path.insert(0, str(WF_DIR))

from workflow_engine import PortableWorkflowEngine, WorkflowStore  # noqa: E402


def _quotas(*, codex_used: float = 25.0, gemini_used: float = 30.0, claude_used: float = 35.0, local_online: bool = True) -> dict:
    return {
        "providers": {
            "codex": {"status": "ok", "windows": [{"label": "7d", "used_percent": codex_used}]},
            "gemini": {"status": "ok", "windows": [{"label": "5h", "used_percent": gemini_used}]},
            "claude": {"status": "ok", "windows": [{"label": "5h", "used_percent": claude_used}]},
            "local_ollama": {
                "status": "ok" if local_online else "offline",
                "nodes": [{"id": "workstation", "state": "online" if local_online else "offline"}],
            },
        }
    }


class TestModuleDynamicWorkflows(unittest.TestCase):
    def test_shadow_default_fail_closed_no_runner_and_privacy_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "wf.db"
            eng = PortableWorkflowEngine(WorkflowStore(db), step_runner=None)
            self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)

            # Default mode is shadow (zero execution)
            wf_s = eng.plan_workflow(project="demo", goal="Shadow check", live_quotas=_quotas())
            self.assertEqual(wf_s["mode"], "shadow")
            res_s = eng.run_workflow(wf_s["id"], live_quotas=_quotas())
            self.assertFalse(res_s["ok"])
            self.assertEqual(res_s["code"], "shadow_no_execution")

            # Opt-in without step_runner fails closed unless explicit dry_run=True
            wf_o = eng.plan_workflow(project="demo", goal="Opt-in guard", mode="opt-in", live_quotas=_quotas())
            res_b = eng.run_workflow(wf_o["id"], live_quotas=_quotas())
            self.assertFalse(res_b["ok"])
            self.assertEqual(res_b["code"], "no_step_runner_configured")

            res_d = eng.run_workflow(wf_o["id"], live_quotas=_quotas(), dry_run=True)
            self.assertTrue(res_d["ok"])
            self.assertTrue(res_d["workflow"]["usage"]["dry_run"])

            # Confidential routes strictly to local_ollama and blocks if offline
            wf_c = eng.plan_workflow(project="priv", goal="Private doc", mode="opt-in", privacy_class="confidential", live_quotas=_quotas(local_online=True))
            self.assertTrue(all(s["assigned_provider"] == "local_ollama" for s in wf_c["steps"]))
            wf_off = eng.plan_workflow(project="priv", goal="Private doc", mode="opt-in", privacy_class="confidential", live_quotas=_quotas(local_online=False))
            self.assertEqual(wf_off["status"], "blocked")

            # Secret in goal, cycle in DAG, and same-provider critic pin all fail closed
            with self.assertRaises(ValueError):
                eng.plan_workflow(project="demo", goal="Use ghp_" + "A" * 24)
            with self.assertRaises(ValueError):
                eng.plan_workflow(project="demo", goal="Cycle", mode="opt-in", custom_steps=[
                    {"key": "a", "title": "A", "depends_on": ["b"]},
                    {"key": "b", "title": "B", "depends_on": ["a"]},
                ])
            with self.assertRaises(ValueError):
                eng.plan_workflow(project="demo", goal="Same critic", mode="opt-in", custom_steps=[
                    {"key": "i", "title": "Impl", "kind": "implement", "provider": "codex"},
                    {"key": "c", "title": "Crit", "kind": "critic", "depends_on": ["i"], "provider": "codex"},
                ])

    def test_parallel_diamond_failover_cross_critic_and_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            barrier = threading.Barrier(2, timeout=3.0)
            attempts: dict[str, list[str]] = {}
            lock = threading.Lock()

            def runner(wf, step):
                with lock:
                    attempts.setdefault(step["title"], []).append(step["assigned_provider"])
                    n = len(attempts[step["title"]])
                if step["title"] in {"Branch A", "Branch B"} and n == 1:
                    barrier.wait()
                if step["title"] == "Critic" and n == 1:
                    return {"ok": False, "error": "step_timeout"}
                return {"ok": True, "summary": f"done by {step['assigned_provider']}", "verdict": "PASS"}

            eng = PortableWorkflowEngine(
                WorkflowStore(Path(td) / "wf.db"),
                step_runner=runner,
                available_providers={"codex", "gemini", "local_ollama"},
            )
            wf = eng.plan_workflow(
                project="diamond",
                goal="Parallel diamond with critic failover",
                mode="opt-in",
                custom_steps=[
                    {"key": "a", "title": "Branch A", "kind": "research", "provider": "local_ollama"},
                    {"key": "b", "title": "Branch B", "kind": "research", "provider": "gemini"},
                    {"key": "i", "title": "Impl", "kind": "implement", "depends_on": ["a", "b"], "provider": "codex"},
                    {"key": "c", "title": "Critic", "kind": "critic", "depends_on": ["i"], "provider": "gemini"},
                ],
                live_quotas=_quotas(),
            )
            res = eng.run_workflow(wf["id"], live_quotas=_quotas())
            self.assertTrue(res["ok"], res)
            self.assertGreaterEqual(res["workflow"]["usage"]["max_observed_concurrency"], 2)
            # Critic timed out on gemini and MUST escalate to local_ollama, NEVER codex (implementer)
            self.assertEqual(attempts["Critic"], ["gemini", "local_ollama"])
            self.assertEqual(res["workflow"]["critic_result"]["provider"], "local_ollama")

            # Crash recovery resets running state cleanly
            wf2 = eng.plan_workflow(project="rec", goal="Crash recovery", mode="opt-in", live_quotas=_quotas())
            with eng.store.connect() as conn:
                conn.execute("UPDATE workflows SET status = 'running' WHERE id = ?", (wf2["id"],))
                conn.execute("UPDATE workflow_steps SET status = 'running', attempts = 2 WHERE id = ?", (wf2["steps"][0]["id"],))
            rec = eng.recover_after_restart()
            self.assertEqual(rec["recovered_workflows"], 1)
            self.assertEqual(rec["recovered_steps"], 1)

    def test_implement_failover_deconflicts_critic_paused_guard_exceptions_and_no_payg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Implementer failing onto critic's provider MUST deconflict pending critic (never same-model grading)
            seen: dict[str, list[str]] = {}

            def impl_fail_runner(wf, step):
                seen.setdefault(step["kind"], []).append(step["assigned_provider"])
                if step["kind"] == "implement" and len(seen["implement"]) == 1:
                    return {"ok": False, "error": "impl_crash"}
                return {"ok": True, "summary": "ok ghp_" + "Z" * 24, "verdict": "PASS"}

            eng = PortableWorkflowEngine(
                WorkflowStore(Path(td) / "deconf.db"),
                step_runner=impl_fail_runner,
                available_providers={"codex", "gemini", "local_ollama"},
            )
            wf = eng.plan_workflow(
                project="deconf",
                goal="Deconflict critic on implement failover",
                mode="opt-in",
                custom_steps=[
                    {"key": "i", "title": "Impl", "kind": "implement", "provider": "codex"},
                    {"key": "c", "title": "Crit", "kind": "critic", "depends_on": ["i"], "provider": "gemini"},
                ],
                live_quotas=_quotas(),
            )
            res = eng.run_workflow(wf["id"], live_quotas=_quotas())
            self.assertTrue(res["ok"], res)
            impl_prov = [s["assigned_provider"] for s in res["workflow"]["steps"] if s["kind"] == "implement"][0]
            crit_prov = res["workflow"]["critic_result"]["provider"]
            self.assertNotEqual(impl_prov, crit_prov)
            self.assertNotIn("ghp_", json.dumps(res["workflow"]["evidence"]))

            # 2. Paused workflow refuses run_workflow() until resume()
            wf_p = eng.plan_workflow(project="p", goal="Pause guard", mode="opt-in", live_quotas=_quotas())
            eng.pause(wf_p["id"])
            res_p = eng.run_workflow(wf_p["id"], live_quotas=_quotas())
            self.assertFalse(res_p["ok"])
            self.assertEqual(res_p["code"], "workflow_paused")

            # 3. Unhandled runner exception in parallel batch fails cleanly without leaving 'running' status
            def boom_runner(w, s):
                if s["title"] == "Boom":
                    raise RuntimeError("boom token ghp_" + "B" * 24)
                return {"ok": True, "summary": "ok", "verdict": "PASS"}

            eng_ex = PortableWorkflowEngine(
                WorkflowStore(Path(td) / "ex.db"),
                step_runner=boom_runner,
                available_providers={"codex", "gemini"},
            )
            wf_ex = eng_ex.plan_workflow(
                project="ex",
                goal="Parallel exception safety",
                mode="opt-in",
                custom_steps=[
                    {"key": "a", "title": "Boom", "kind": "research", "provider": "codex"},
                    {"key": "b", "title": "Ok", "kind": "research", "provider": "gemini"},
                ],
                live_quotas=_quotas(),
            )
            res_ex = eng_ex.run_workflow(wf_ex["id"], live_quotas=_quotas())
            self.assertFalse(res_ex["ok"])
            self.assertEqual(res_ex["workflow"]["status"], "failed")
            self.assertNotIn("ghp_", json.dumps(res_ex["workflow"]))

            # 4. Fail-closed No-PAYG rejects omitted no_payg and non-allowlisted tiers
            eng_payg = PortableWorkflowEngine(
                WorkflowStore(Path(td) / "payg.db"),
                step_runner=lambda w, s: {"ok": True, "summary": "ok"},
                catalog={
                    "codex": {"tier": "subscription", "no_payg": True, "capabilities": ["coding"]},
                    "omit_flag": {"tier": "subscription", "capabilities": ["coding"]},
                    "api_tier": {"tier": "api", "no_payg": True, "capabilities": ["coding"]},
                },
            )
            for bad_pin in ("omit_flag", "api_tier"):
                with self.assertRaises(ValueError):
                    eng_payg.plan_workflow(
                        project="payg",
                        goal="Reject bad catalog",
                        mode="opt-in",
                        custom_steps=[{"key": "s", "title": "S", "kind": "execute", "provider": bad_pin}],
                        live_quotas=_quotas(),
                    )

            # 5. Symlinked DB / WAL sidecar refused
            real_f = Path(td) / "real.db"
            real_f.write_text("x", encoding="utf-8")
            sym_db = Path(td) / "sym.db"
            sym_db.symlink_to(real_f)
            with self.assertRaises(OSError):
                WorkflowStore(sym_db)
            Path(f"{Path(td) / 'wal_sym.db'}-wal").symlink_to(real_f)
            with self.assertRaises(OSError):
                WorkflowStore(Path(td) / "wal_sym.db")

    def test_cli_demo_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [sys.executable, str(WF_DIR / "workflow_cli.py"), "--db", str(Path(td) / "demo.db"), "demo"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["workflow"]["status"], "completed")
            self.assertNotEqual(data["workflow"]["critic_result"]["provider"], "codex")


if __name__ == "__main__":
    unittest.main()
