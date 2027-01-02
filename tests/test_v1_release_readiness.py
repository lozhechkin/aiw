from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
README = REPO_ROOT / "README.md"
EXTERNAL_ACCEPTANCE = REPO_ROOT / "docs" / "EXTERNAL-ACCEPTANCE.md"
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)\s]*)?\)")


def _build_synthetic_wheel(dist_dir: Path, version: str) -> Path:
    """Build a valid PEP 427 wheel containing the real repository modules and verified RECORD."""
    wheel_name = f"aiwa-{version}-py3-none-any.whl"
    wheel_path = dist_dir / wheel_name
    dist_info = f"aiwa-{version}.dist-info"
    py_modules = [
        "aiworkspace.py",
        "deploy.py",
        "integrations.py",
        "markdown_docs.py",
        "release_dist.py",
        "status_cards.py",
        "skills_bundle.py",
        "skills_mirror.py",
        "workspace_ops.py",
    ]

    entries: list[tuple[str, bytes]] = []
    for mod in py_modules:
        entries.append((f"aiwa/{mod}", (REPO_ROOT / "aiwa" / mod).read_bytes()))
    entries.append(("aiwa/__init__.py", (REPO_ROOT / "aiwa" / "__init__.py").read_bytes()))
    for tmpl in sorted((REPO_ROOT / "templates").glob("*.md")):
        entries.append((f"aiwa_templates/{tmpl.name}", tmpl.read_bytes()))

    entries.append((
        f"{dist_info}/METADATA",
        f"Metadata-Version: 2.1\nName: aiwa\nVersion: {version}\n".encode("utf-8"),
    ))
    entries.append((
        f"{dist_info}/WHEEL",
        b"Wheel-Version: 1.0\nGenerator: aiwa-test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    ))
    entries.append((
        f"{dist_info}/entry_points.txt",
        b"[console_scripts]\naiwa = aiworkspace:main\n",
    ))

    record_lines: list[str] = []
    for arcname, data in entries:
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        record_lines.append(f"{arcname},sha256={digest},{len(data)}")
    record_lines.append(f"{dist_info}/RECORD,,")
    entries.append((f"{dist_info}/RECORD", ("\n".join(record_lines) + "\n").encode("utf-8")))

    with zipfile.ZipFile(wheel_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in entries:
            zf.writestr(arcname, data)
    return wheel_path


class V1ReleaseReadinessTests(unittest.TestCase):
    def _run_cli(
        self,
        *args: str,
        env_extra: dict[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def test_readme_and_external_acceptance_links_resolve(self) -> None:
        for doc in (README, EXTERNAL_ACCEPTANCE):
            text = doc.read_text(encoding="utf-8")
            links = LINK_RE.findall(text)
            self.assertTrue(links, f"Expected markdown links in {doc.name}")
            for target in links:
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (doc.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative link in {doc.name}: {target} -> {resolved}",
                )

    def test_end_to_end_v1_workspace_lifecycle_tasks_archive_restore_and_skills_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            ws = tmp / "workspace"
            state_home = tmp / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            # 1. Setup workspace + project + add task + list tasks (--shareable).
            self._run_cli("setup", str(ws), "alpha", env_extra=env)
            self._run_cli(
                "task-add", str(ws), "alpha",
                "--task", "Verify 1.0 lifecycle from /Users/tester/local-note.md",
                "--owner", "tester",
                "--evidence", "Release check",
                "--status", "Open",
                "--next-action", "Run archive and restore",
                env_extra=env,
            )
            listed = json.loads(
                self._run_cli("task-list", str(ws), "--open-only", "--shareable", "--json", env_extra=env).stdout
            )
            self.assertEqual(listed["project"], "alpha")
            self.assertEqual(len(listed["items"]), 1)
            self.assertNotIn("/Users/tester", listed["items"][0]["task"])

            # 2. Archive project -> inspect archive -> restore project -> check + doctor --json --hints.
            archived = json.loads(
                self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-10", "--json", env_extra=env).stdout
            )
            self.assertTrue(archived["archived"])
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            snaps = json.loads(
                self._run_cli("project-restore", str(ws), "alpha", "--list", "--json", env_extra=env).stdout
            )
            self.assertEqual(len(snaps["snapshots"]), 1)
            self.assertEqual(snaps["snapshots"][0]["snapshot"], "project-2026-12-10")

            restored = json.loads(
                self._run_cli("project-restore", str(ws), "alpha", "--select", "--json", env_extra=env).stdout
            )
            self.assertTrue(restored["restored"])
            self.assertTrue((ws / "10 Projects" / "alpha" / "TASKS.md").is_file())

            # 3. Portable skills bundle -> install -> skills-verify clean.
            skills_src = tmp / "skills-src"
            (skills_src / "demo-skill").mkdir(parents=True)
            (skills_src / "demo-skill" / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: Readiness check skill.\n---\n# Demo\n",
                encoding="utf-8",
            )
            bundle_dir = tmp / "skills-bundle"
            install_dir = tmp / "skills-installed"
            self._run_cli(
                "skills-bundle", "--skill-dir", str(skills_src / "demo-skill"), "--output", str(bundle_dir), "--revision", "1.0.0", env_extra=env
            )
            self._run_cli("skills-install", str(bundle_dir), str(install_dir), env_extra=env)
            verified = json.loads(
                self._run_cli(
                    "skills-verify", "--bundle", str(bundle_dir), "--installed", str(install_dir), "--json", env_extra=env
                ).stdout
            )
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["modified"], [])
            self.assertEqual(verified["missing"], [])
            self.assertEqual(verified["clean"], ["demo-skill/SKILL.md"])

            # 4. Workspace check + doctor --json --hints both pass cleanly.
            self._run_cli("check", str(ws), env_extra=env)
            doc = json.loads(self._run_cli("doctor", "--root", str(ws), "--json", "--hints", env_extra=env).stdout)
            self.assertTrue(doc["ok"])

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH ssh-keygen is required")
    def test_signed_wheel_release_manifest_and_verify_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            dist_dir = tmp / "dist"
            dist_dir.mkdir()
            version = self._run_cli("--version").stdout.strip().split()[-1]
            _build_synthetic_wheel(dist_dir, version)

            key_path = tmp / "release_ed25519"
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
                check=True,
                capture_output=True,
                text=True,
            )
            pub = (tmp / "release_ed25519.pub").read_text(encoding="utf-8").strip()
            identity = "release@example.invalid"
            allowed = tmp / "allowed_signers"
            allowed.write_text(f'{identity} namespaces="aiwa-release-v1" {pub}\n', encoding="utf-8")

            manifest_res = json.loads(
                self._run_cli(
                    "release-manifest",
                    str(dist_dir),
                    "--signing-key", str(key_path),
                    "--signer-identity", identity,
                    "--allowed-signers", str(allowed),
                    "--json",
                ).stdout
            )
            self.assertTrue(manifest_res["signed"])
            self.assertTrue((dist_dir / "SHA256SUMS.ssig").is_file())

            verify_res = json.loads(
                self._run_cli(
                    "release-verify",
                    str(dist_dir),
                    "--allowed-signers", str(allowed),
                    "--signer-identity", identity,
                    "--json",
                ).stdout
            )
            self.assertTrue(verify_res["verified"])
            self.assertEqual(len(verify_res["artifacts"]), 1)


if __name__ == "__main__":
    unittest.main()
