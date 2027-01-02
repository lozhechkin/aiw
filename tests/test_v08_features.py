from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class V08FeaturesTests(unittest.TestCase):
    def _run_cli(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def test_discover_sync_finds_multiple_providers_and_workspaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "Syncthing-Work" / "AIWA"
            (ws / "10 Projects").mkdir(parents=True)
            (ws / "99 System").mkdir(parents=True)
            (root / "Dropbox").mkdir()

            data = json.loads(self._run_cli("discover-sync", "--search-root", str(root), "--json").stdout)
            by_provider = {item["provider"]: item for item in data["syncFolders"]}
            self.assertEqual(set(by_provider.keys()), {"dropbox", "syncthing"})
            self.assertEqual(by_provider["syncthing"]["workspaceCandidates"], [str(ws.relative_to(root))])

    def test_milestones_rolls_up_dependencies_cycles_and_omits_confidential(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self._run_cli("init", str(ws))
            self._run_cli("new", str(ws), "core")
            self._run_cli("new", str(ws), "app")
            self._run_cli("new", str(ws), "secret")

            (ws / "10 Projects" / "core" / "PROJECT.md").write_text(
                "---\ntitle: Core\nmilestone: v0.8\n---\n# Core\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "core" / "TASKS.md").write_text(
                "| Task | Owner | Evidence | Status | Next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| Build core | agent | pending | Open | ship |\n",
                encoding="utf-8",
            )
            (ws / "10 Projects" / "app" / "PROJECT.md").write_text(
                "---\ntitle: App\nmilestone: v0.8\ndepends_on: [core, secret]\n---\n# App\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "secret" / "PROJECT.md").write_text(
                "---\ntitle: Secret\nmilestone: v0.8\nsensitivity: confidential\n---\n# Secret\n", encoding="utf-8"
            )

            scope = Path(tmp) / "scope.json"
            scope.write_text(json.dumps({"core": "public", "app": "personal", "secret": "confidential"}))
            args = ("milestones", str(ws), "--scope", str(scope))
            data = json.loads(self._run_cli(*args, "--project", "core", "--project", "app", "--json").stdout)
            self.assertNotEqual(self._run_cli(*args, "--project", "secret", check=False).returncode, 0)
            self.assertNotEqual(self._run_cli(*args, "--project", "not-listed", check=False).returncode, 0)
            self.assertNotIn("secret", json.dumps(data))
            self.assertTrue(data["missingDependencies"])
            scope.write_text(json.dumps({"secret": "public"}))
            conflict = self._run_cli(*args, "--project", "secret", check=False)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("conflicts", conflict.stderr)
            self.assertEqual(data["projectCount"], 2)
            v08 = data["milestones"][0]
            app = next(p for p in v08["projects"] if p["slug"] == "app")
            self.assertEqual(app["blockedBy"], ["core"])
            self.assertEqual(app["state"], "blocked")

    def test_milestones_filter_validates_name_and_scopes_cycles_and_untrusted_scope_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self._run_cli("init", str(ws))
            for slug in ("core", "cyc-a", "cyc-b"):
                self._run_cli("new", str(ws), slug)

            (ws / "10 Projects" / "core" / "PROJECT.md").write_text(
                "---\nmilestone: v0.8\ndepends_on: [unselected]\n---\n# Core\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "cyc-a" / "PROJECT.md").write_text(
                "---\nmilestone: v0.9\ndepends_on: [cyc-b]\n---\n# Cyc A\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "cyc-b" / "PROJECT.md").write_text(
                "---\nmilestone: v0.9\ndepends_on: [cyc-a]\n---\n# Cyc B\n", encoding="utf-8"
            )

            scope = Path(tmp) / "scope.json"
            scope_payload = {"core": "public", "cyc-a": "public", "cyc-b": "public"}
            scope.write_text(json.dumps(scope_payload), encoding="utf-8")

            # Filtering to v0.8 omits v0.9 cycles while keeping v0.8 missing dependency
            v08_only = json.loads(
                self._run_cli(
                    "milestones",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--project",
                    "cyc-a",
                    "--project",
                    "cyc-b",
                    "--milestone",
                    "v0.8",
                    "--json",
                ).stdout
            )
            self.assertEqual(v08_only["projectCount"], 1)
            self.assertEqual(v08_only["dependencyCycles"], [])
            self.assertEqual(
                v08_only["missingDependencies"],
                [{"project": "core", "missingDependency": "outside selected scope"}],
            )

            # Filtering to v0.9 includes the v0.9 cycle and omits v0.8 missing dependency
            v09_only = json.loads(
                self._run_cli(
                    "milestones",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--project",
                    "cyc-a",
                    "--project",
                    "cyc-b",
                    "--milestone",
                    "v0.9",
                    "--json",
                ).stdout
            )
            self.assertEqual(v09_only["projectCount"], 2)
            self.assertEqual(v09_only["missingDependencies"], [])
            self.assertEqual(v09_only["dependencyCycles"], [["cyc-a", "cyc-b", "cyc-a"]])

            # Invalid milestone names are rejected
            for bad_milestone in ("", "bad milestone!", "../escape"):
                bad = self._run_cli(
                    "milestones",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--milestone",
                    bad_milestone,
                    check=False,
                )
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn("Invalid milestone filter", bad.stderr)

            # Scope files inside untrusted workspace directories are rejected
            for untrusted_rel in ("10 Projects/core/scope.json", "00 Inbox/scope.json", "99 System/scope.json"):
                untrusted_scope = ws / untrusted_rel
                untrusted_scope.write_text(json.dumps(scope_payload), encoding="utf-8")
                denied = self._run_cli(
                    "milestones",
                    str(ws),
                    "--scope",
                    str(untrusted_scope),
                    "--project",
                    "core",
                    check=False,
                )
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("outside project and inbox directories", denied.stderr)

    def test_scoped_report_includes_milestone_rollup_and_masks_unselected_projects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            state_home = tmp_path / "state"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(state_home))

            self._run_cli("init", str(ws), env=env)
            self._run_cli("new", str(ws), "core", "--github", "https://github.com/example/core-repo", env=env)
            self._run_cli("new", str(ws), "app", env=env)
            self._run_cli("new", str(ws), "cyc-a", env=env)
            self._run_cli("new", str(ws), "cyc-b", env=env)
            self._run_cli("new", str(ws), "secret", "--github", "https://github.com/example/secret-repo", env=env)
            # Mark the confidential project active to verify activeProject masking in scoped reports
            self._run_cli("select", str(ws), "secret", env=env)

            (ws / "10 Projects" / "core" / "PROJECT.md").write_text(
                "---\nmilestone: v0.8\n---\n# Core\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "core" / "HANDOFF.md").write_text(
                "# Latest handoff\n\n"
                "- Date: 2026-12-09\n"
                "- Last verified result: Synced staging https://deploy_user:secret_tok_77@internal.example.invalid/feed\n"
                "- Evidence: Local log\n"
                "- Decisions: None.\n"
                "- Open questions or blockers: None.\n"
                "- Next action: Ship core API\n",
                encoding="utf-8",
            )
            self._run_cli(
                "task-add",
                str(ws),
                "core",
                "--task",
                "Ship core API",
                "--owner",
                "AIWA",
                "--evidence",
                "pending",
                "--next-action",
                "Finish implementation",
                "--status",
                "Open",
                env=env,
            )
            (ws / "10 Projects" / "app" / "PROJECT.md").write_text(
                "---\nmilestone: v0.8\ndepends_on: [core, secret]\n---\n# App\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "cyc-a" / "PROJECT.md").write_text(
                "---\nmilestone: v0.9\ndepends_on: [cyc-b]\n---\n# Cyc A\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "cyc-b" / "PROJECT.md").write_text(
                "---\nmilestone: v0.9\ndepends_on: [cyc-a]\n---\n# Cyc B\n", encoding="utf-8"
            )
            secret_dir = ws / "10 Projects" / "secret"
            (secret_dir / "PROJECT.md").write_text(
                "---\nmilestone: v0.8\nsensitivity: confidential\n---\n# Secret\n", encoding="utf-8"
            )
            # Corrupt unselected project's DEPLOY.json so unscoped check fails while scoped reports never open it
            (secret_dir / "DEPLOY.json").write_text("unfinished", encoding="utf-8")
            self.assertNotEqual(self._run_cli("check", str(ws), env=env, check=False).returncode, 0)

            scope = tmp_path / "scope.json"
            scope.write_text(
                json.dumps(
                    {
                        "core": "public",
                        "app": "personal",
                        "cyc-a": "public",
                        "cyc-b": "public",
                        "secret": "confidential",
                    }
                ),
                encoding="utf-8",
            )

            # Flag-combination and scope-violation checks must fail without writing any inbox report
            for bad_args in (
                ("report", str(ws), "--project", "core", "--write-inbox", "--date", "2026-12-09"),
                ("report", str(ws), "--scope", str(scope), "--write-inbox", "--date", "2026-12-09"),
                ("report", str(ws), "--milestone", "v0.8", "--write-inbox", "--date", "2026-12-09"),
                (
                    "report",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "secret",
                    "--write-inbox",
                    "--date",
                    "2026-12-09",
                ),
            ):
                failed = self._run_cli(*bad_args, env=env, check=False)
                self.assertNotEqual(failed.returncode, 0)
            self.assertEqual([p for p in (ws / "00 Inbox").iterdir() if p.name != ".gitkeep"], [])

            # Lock the unselected confidential directory on POSIX to prove scoped report never stats/reads inside it
            lock_secret = os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0
            if lock_secret:
                os.chmod(secret_dir, 0)
            try:
                # Run scoped report across authorized projects and write to 00 Inbox
                scoped_proc = self._run_cli(
                    "report",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--project",
                    "app",
                    "--project",
                    "cyc-a",
                    "--project",
                    "cyc-b",
                    "--write-inbox",
                    "--date",
                    "2026-12-09",
                    "--json",
                    env=env,
                )
            finally:
                if lock_secret:
                    os.chmod(secret_dir, stat.S_IRWXU)
            scoped = json.loads(scoped_proc.stdout)
            self.assertIsNone(scoped["workspace"])
            self.assertIsNone(scoped["activeProject"])
            self.assertEqual(scoped["projectCount"], 4)
            self.assertEqual([p["slug"] for p in scoped["projects"]], ["app", "core", "cyc-a", "cyc-b"])
            self.assertNotIn("secret_tok_77", scoped_proc.stdout)
            self.assertIn("[credentialed URL omitted]", scoped_proc.stdout)
            self.assertNotIn(str(tmp_path), scoped_proc.stdout)
            self.assertNotIn("secret", json.dumps(scoped))
            self.assertNotIn("secret-repo", json.dumps(scoped))
            self.assertIsNotNone(scoped["milestoneRollup"])
            self.assertEqual(scoped["milestoneRollup"]["dependencyCycles"], [["cyc-a", "cyc-b", "cyc-a"]])
            self.assertEqual(
                scoped["milestoneRollup"]["missingDependencies"],
                [{"project": "app", "missingDependency": "outside selected scope"}],
            )
            unverified_blob = "\n".join(scoped["unverified"])
            self.assertIn("Blocker: dependency cycle detected (`cyc-a -> cyc-b -> cyc-a`).", unverified_blob)
            self.assertIn("Project `app` depends on a project `outside selected scope`.", unverified_blob)
            self.assertIn("Project `app` is blocked by incomplete upstream dependency (`core`).", unverified_blob)

            inbox_report = ws / "00 Inbox" / "status-report-2026-12-09.md"
            md_text = inbox_report.read_text(encoding="utf-8")
            self.assertIn("## Milestones and dependencies", md_text)
            self.assertIn("| `v0.8` | blocked | 2 | 1 | 1 | 0 |", md_text)
            self.assertIn("Cycle: `cyc-a -> cyc-b -> cyc-a`", md_text)
            self.assertNotIn("secret", md_text)
            self.assertNotIn(str(tmp_path), md_text)

            # Repeat run on the same date is idempotent
            repeat_scoped = json.loads(
                self._run_cli(
                    "report",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--project",
                    "app",
                    "--project",
                    "cyc-a",
                    "--project",
                    "cyc-b",
                    "--write-inbox",
                    "--date",
                    "2026-12-09",
                    "--json",
                    env=env,
                ).stdout
            )
            self.assertFalse(repeat_scoped["writtenFiles"][0]["updated"])

            # Milestone-filtered report restricts projects and cycles to v0.8
            v08_report = json.loads(
                self._run_cli(
                    "report",
                    str(ws),
                    "--scope",
                    str(scope),
                    "--project",
                    "core",
                    "--project",
                    "app",
                    "--project",
                    "cyc-a",
                    "--project",
                    "cyc-b",
                    "--milestone",
                    "v0.8",
                    "--date",
                    "2026-12-09",
                    "--json",
                    env=env,
                ).stdout
            )
            self.assertEqual(v08_report["projectCount"], 2)
            self.assertEqual([p["slug"] for p in v08_report["projects"]], ["app", "core"])
            self.assertEqual(v08_report["milestoneRollup"]["dependencyCycles"], [])

            # Scoped --include-github queries only authorized project repositories, never secret-repo
            from aiwa import aiworkspace

            queried_repos: list[dict] = []

            def fake_pr_queue(repo_map):
                queried_repos.append(dict(repo_map))
                return {
                    "complete": True,
                    "repositories": [
                        {
                            "repository": repo,
                            "projects": slugs,
                            "ok": True,
                            "error": None,
                            "pullRequests": [
                                {
                                    "number": 11,
                                    "title": "Leak https://u:pw@ci.example.invalid/build",
                                    "url": f"https://github.com/{repo}/pull/11",
                                    "state": "OPEN",
                                    "isDraft": False,
                                    "mergeable": "MERGEABLE",
                                    "headRefOid": "a" * 40,
                                    "checksReported": True,
                                    "checksState": "passing",
                                    "passingChecks": ["ci=SUCCESS"],
                                    "statusCheckRollup": [{"name": "internal runner metadata"}],
                                    "pendingChecks": [],
                                    "failingChecks": [],
                                }
                            ],
                        }
                        for repo, slugs in sorted(repo_map.items())
                    ],
                }

            with patch.object(aiworkspace, "lookup_checkout", side_effect=AssertionError("unexpected checkout read")), patch.object(aiworkspace.integrations, "pull_request_queue", side_effect=fake_pr_queue):
                gh_report_data, gh_md = aiworkspace.scheduled_report(
                    ws,
                    include_github=True,
                    date_str="2026-12-09",
                    projects=["core", "app"],
                    scope_path=scope,
                )
            self.assertEqual(queried_repos, [{"example/core-repo": ["core"]}])
            self.assertNotIn("internal runner metadata", json.dumps(gh_report_data))
            self.assertNotIn("secret-repo", json.dumps(gh_report_data))
            self.assertNotIn("u:pw@", json.dumps(gh_report_data))
            self.assertNotIn("u:pw@", gh_md)
            self.assertIn("[credentialed URL omitted]", gh_md)

    def test_scoped_stage_uses_record_without_hashing_local_target(self):
        from aiwa import aiworkspace
        from unittest.mock import patch
        stage = {"targetDir": "example-build", "date": "2026-12-09",
                 "buildDigest": "0" * 64, "localVerified": True, "urlVerified": False}
        with patch.object(aiworkspace.deploy, "build_manifest", side_effect=AssertionError("unexpected read")):
            data = aiworkspace._inspect_deploy_stage(stage, inspect_local=False)
        self.assertEqual(data["localStatus"], "not_checked")

    def test_doctor_sync_discovery_and_hints(self) -> None:
        # --sync-provider without --sync-search-root returns structured failure in --json mode
        missing_root = self._run_cli("doctor", "--sync-provider", "syncthing", "--json", check=False)
        self.assertEqual(missing_root.returncode, 1)
        self.assertIn("--sync-provider requires --sync-search-root.", json.loads(missing_root.stdout)["failures"])

        with tempfile.TemporaryDirectory() as tmp:
            search_root = Path(tmp) / "sync-parent"
            ws = search_root / "Syncthing-Work" / "AIWorkspace"
            (ws / "10 Projects").mkdir(parents=True)
            (ws / "99 System").mkdir(parents=True)
            (search_root / "Dropbox").mkdir()

            ok = json.loads(
                self._run_cli(
                    "doctor",
                    "--sync-search-root",
                    str(search_root),
                    "--sync-provider",
                    "syncthing",
                    "--json",
                ).stdout
            )
            self.assertTrue(ok["ok"])
            self.assertTrue(
                any("Sync folder available [syncthing]: Syncthing-Work (workspaces: 1)" in m for m in ok["messages"])
            )
            self.assertFalse(any("dropbox" in m.lower() for m in ok["messages"]))

            if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0:
                locked = search_root / "OneDrive-Locked"
                locked.mkdir()
                os.chmod(locked, 0)
                try:
                    bad = self._run_cli(
                        "doctor",
                        "--sync-search-root",
                        str(search_root),
                        "--sync-provider",
                        "onedrive",
                        "--json",
                        check=False,
                    )
                    self.assertEqual(bad.returncode, 1)
                    bad_data = json.loads(bad.stdout)
                    self.assertFalse(bad_data["ok"])
                    self.assertTrue(any("Sync folder permission" in f for f in bad_data["failures"]))
                    self.assertTrue(any("discover-sync" in h["hint"] for h in bad_data["hints"]))
                finally:
                    os.chmod(locked, stat.S_IRWXU)

    def test_two_hosts_different_sync_backends_satisfy_check_and_summary_without_path_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            remote_repo = base / "remote-demo.git"
            seed_repo = base / "seed-demo"
            seed_repo.mkdir(parents=True)

            subprocess.run(["git", "init", "--quiet", "--bare", str(remote_repo)], check=True)
            subprocess.run(["git", "init", "--quiet", "-b", "main", str(seed_repo)], check=True)
            (seed_repo / "README.md").write_text("# Multi-host demo\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed_repo), "add", "README.md"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(seed_repo),
                    "-c",
                    "user.name=MultiHost",
                    "-c",
                    "user.email=multihost@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "Initial commit",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(seed_repo), "remote", "add", "origin", str(remote_repo)], check=True)
            subprocess.run(["git", "-C", str(seed_repo), "push", "--quiet", "-u", "origin", "main"], check=True)
            subprocess.run(["git", "-C", str(remote_repo), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)

            repo_url = "https://github.com/example/multihost-demo"

            # Host A: Google Drive backend
            host_a = base / "host-a"
            host_a_sync_parent = host_a / "cloud"
            host_a_ws = host_a_sync_parent / "Google Drive" / "My Drive" / "AIWorkspace"
            host_a_checkout = host_a / "projects" / "demo"
            host_a_state = host_a / "state"
            for d in (host_a_ws.parent, host_a_checkout.parent, host_a_state):
                d.mkdir(parents=True, exist_ok=True)
            env_a = dict(
                os.environ,
                HOME=str(host_a / "home"),
                XDG_CONFIG_HOME=str(host_a / "xdg"),
                AIWORKSPACE_STATE_HOME=str(host_a_state),
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0=f"url.file://{remote_repo}.insteadOf",
                GIT_CONFIG_VALUE_0=repo_url,
            )

            self._run_cli(
                "setup",
                str(host_a_ws),
                "demo",
                "--github",
                repo_url,
                "--checkout",
                str(host_a_checkout),
                env=env_a,
            )
            self._run_cli("select", str(host_a_ws), "demo", env=env_a)
            self._run_cli(
                "close",
                str(host_a_ws),
                "demo",
                "--task",
                "Verify portable sync state across two backends",
                "--task-owner",
                "AIWA",
                "--task-status",
                "Done",
                "--result",
                "Recorded portable milestone state on Host A.",
                "--evidence",
                "check + summary verified",
                "--next-action",
                "Continue from Host B via Syncthing.",
                "--date",
                "2026-12-09",
                env=env_a,
            )
            scope_a = host_a / "scope.json"
            scope_a.write_text(json.dumps({"demo": "public"}), encoding="utf-8")
            self._run_cli(
                "report",
                str(host_a_ws),
                "--scope",
                str(scope_a),
                "--project",
                "demo",
                "--write-inbox",
                "--date",
                "2026-12-09",
                env=env_a,
            )
            self._run_cli(
                "status-card",
                str(host_a_ws),
                "demo",
                "--output",
                str(host_a_ws / "20 Library" / "demo-card.md"),
                env=env_a,
            )

            disc_a = json.loads(
                self._run_cli(
                    "discover-sync",
                    "--search-root",
                    str(host_a_sync_parent),
                    "--provider",
                    "google-drive",
                    "--json",
                    env=env_a,
                ).stdout
            )
            self.assertEqual(
                disc_a["syncFolders"][0]["workspaceCandidates"],
                [str(Path("Google Drive") / "My Drive" / "AIWorkspace")],
            )
            self._run_cli("check", str(host_a_ws), env=env_a)
            summary_a = json.loads(self._run_cli("summary", str(host_a_ws), "--json", env=env_a).stdout)
            self.assertEqual(summary_a["projects"][0]["checkout"]["status"], "verified")

            # Assert zero machine-local paths leaked into shared workspace files on Host A
            for shared_file in host_a_ws.rglob("*"):
                if shared_file.is_file():
                    content = shared_file.read_text(encoding="utf-8")
                    self.assertNotIn("host-a", content, msg=f"Host A path leaked into {shared_file}")
                    self.assertNotIn(str(base), content, msg=f"Temp root path leaked into {shared_file}")

            # Host B: Syncthing backend receiving synced workspace folder + Syncthing markers
            host_b = base / "host-b"
            host_b_sync_parent = host_b / "sync"
            host_b_syncthing_root = host_b_sync_parent / "Syncthing-Work"
            host_b_ws = host_b_syncthing_root / "AIWorkspace"
            host_b_checkout = host_b / "repos" / "demo"
            host_b_state = host_b / "state"
            for d in (host_b_syncthing_root, host_b_checkout.parent, host_b_state):
                d.mkdir(parents=True, exist_ok=True)
            shutil.copytree(host_a_ws, host_b_ws)
            (host_b_syncthing_root / ".stfolder").mkdir()
            (host_b_ws / ".stfolder").mkdir()
            (host_b_ws / "10 Projects" / ".stignore").write_text("*.tmp\n", encoding="utf-8")

            env_b = dict(
                os.environ,
                HOME=str(host_b / "home"),
                XDG_CONFIG_HOME=str(host_b / "xdg"),
                AIWORKSPACE_STATE_HOME=str(host_b_state),
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0=f"url.file://{remote_repo}.insteadOf",
                GIT_CONFIG_VALUE_0=repo_url,
            )

            disc_b = json.loads(
                self._run_cli(
                    "discover-sync",
                    "--search-root",
                    str(host_b_sync_parent),
                    "--provider",
                    "syncthing",
                    "--json",
                    env=env_b,
                ).stdout
            )
            self.assertEqual(
                disc_b["syncFolders"][0]["workspaceCandidates"],
                [str(Path("Syncthing-Work") / "AIWorkspace")],
            )

            # Before local clone on Host B: check passes and summary reports unregistered checkout
            self._run_cli("check", str(host_b_ws), env=env_b)
            summary_b_pre = json.loads(self._run_cli("summary", str(host_b_ws), "--json", env=env_b).stdout)
            self.assertEqual(summary_b_pre["projects"][0]["checkout"]["status"], "unregistered")
            self.assertIsNone(summary_b_pre["projects"][0]["checkout"]["path"])

            # Clone onto Host B's local disk outside the synced folder and verify parity with Host A
            self._run_cli("clone", str(host_b_ws), "demo", str(host_b_checkout), env=env_b)
            self._run_cli("check", str(host_b_ws), env=env_b)
            doc_b = json.loads(self._run_cli("doctor", "--root", str(host_b_ws), "--json", env=env_b).stdout)
            self.assertTrue(doc_b["ok"])

            summary_b = json.loads(self._run_cli("summary", str(host_b_ws), "--json", env=env_b).stdout)
            self.assertEqual(summary_b["projects"][0]["checkout"]["status"], "verified")

            def portable_summary(summary_obj: dict) -> dict:
                return {
                    "activeProject": summary_obj["activeProject"],
                    "projectCount": summary_obj["projectCount"],
                    "taskTotals": summary_obj["taskTotals"],
                    "projects": [
                        {
                            "slug": p["slug"],
                            "active": p["active"],
                            "repository": p["repository"],
                            "checkoutStatus": p["checkout"]["status"],
                            "deploy": p["deploy"],
                            "taskCounts": p["taskCounts"],
                            "openTasks": p["openTasks"],
                            "handoff": p["handoff"],
                        }
                        for p in summary_obj["projects"]
                    ],
                }

            self.assertEqual(portable_summary(summary_a), portable_summary(summary_b))

            # Shared workspace files on Host B still contain zero machine-local paths from either host
            for shared_file in host_b_ws.rglob("*"):
                if shared_file.is_file():
                    content = shared_file.read_text(encoding="utf-8")
                    self.assertNotIn("host-a", content, msg=f"Host A path leaked into {shared_file}")
                    self.assertNotIn("host-b", content, msg=f"Host B path leaked into {shared_file}")
                    self.assertNotIn(str(base), content, msg=f"Temp root path leaked into {shared_file}")

    def test_preview_verify_uses_recorded_manifest_and_mocked_transport_only(self):
        from aiwa import deploy
        from aiwa import workspace_ops
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "10 Projects" / "demo"
            project.mkdir(parents=True)
            (project / "PROJECT.md").write_text("# Demo")
            build = root / "build"
            build.mkdir()
            (build / "index.html").write_text("expected page")
            manifest = deploy.build_manifest(build)
            stage = {"url": "https://preview.invalid/test", "urlVerified": True, "buildDigest": manifest["buildDigest"]}
            with patch.object(deploy, "read_deploy_record", return_value={"preview": stage}), patch.object(
                deploy, "verify_published_url"
            ) as verify:
                scope_file = root / "operator-scope.json"
                scope_file.write_text(json.dumps({"demo": {"sensitivity": "public", "previewUrl": stage["url"]}}))
                scope = workspace_ops.read_project_scope(scope_file, root=root)
                for denied in (
                    {"demo": "public"},
                    {"demo": {"sensitivity": "public"}, "other": scope["demo"]},
                    {"demo": {"sensitivity": "public", "previewUrl": "https://preview.invalid/other"}},
                ):
                    with self.assertRaises(ValueError):
                        workspace_ops.verify_project_preview(root, "demo", denied, build)
                    verify.assert_not_called()
                reply = workspace_ops.verify_project_preview(root, "demo", scope, build)
                verify.assert_called_once_with(stage["url"], manifest)
                self.assertTrue(reply["ok"])
                self.assertNotIn(stage["url"], json.dumps(reply))
                (build / "index.html").write_text("changed")
                with self.assertRaisesRegex(ValueError, "differs"):
                    workspace_ops.verify_project_preview(root, "demo", scope, build)
                verify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
