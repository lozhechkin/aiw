"""Offline tests for public modules/session-hub and modules/gws-bridge (AD-19 clean)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, str(REPO / rel))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPublicSessionHubModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sh = _load("aiw_pub_session_hub", "modules/session-hub/session_hub.py")

    def test_thread_switch_restore_send_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = self.sh.SessionHubStore(Path(td) / "sh.db")
            th = store.create_thread(title="Demo Thread", project="demo", backend="codex", external_session_id="codex-init-1")
            tid = th["id"]
            self.assertEqual(th["active_backend"], "codex")

            sw1 = store.switch_backend(tid, "claude")
            self.assertEqual(sw1["active_backend"], "claude")
            self.assertFalse(sw1["restored"])

            res = store.send_turn(tid, "Hello", exec_fn=lambda b, _e, p: {"ok": True, "text": f"Echo({b}): {p}"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["reply"], "Echo(claude): Hello")

            sw2 = store.switch_backend(tid, "codex")
            self.assertTrue(sw2["restored"])
            self.assertEqual(sw2["external_session_id"], "codex-init-1")

            md = store.export_markdown(tid)
            self.assertIn("# Demo Thread", md)
            self.assertIn("Echo(claude): Hello", md)

    def test_remote_host_validation_and_secret_block(self) -> None:
        parsed = self.sh.parse_remote_backend_hosts("claude=workstation-a,omp=-oProxyCommand=bad")
        self.assertEqual(parsed, {"claude": "workstation-a"})
        syn = "sk-" + "proj-" + ("a" * 24)
        self.assertTrue(self.sh.has_secret(syn))


class TestPublicGwsBridgeModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gws = _load("aiw_pub_gws_bridge", "modules/gws-bridge/gws_bridge.py")

    def test_save_load_0600_and_reject_git_repo_and_bad_perms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tok = Path(td) / "gws-oauth.json"
            self.gws.save_standalone_oauth({"client_id": "cid", "client_secret": "csec", "refresh_token": "rtok"}, tok)
            self.assertEqual(stat.S_IMODE(tok.stat().st_mode), 0o600)
            st = self.gws.detect_status(tok)
            self.assertTrue(st["vendor_independent"])
            self.assertEqual(st["active_provider"], "standalone-oauth")

            os.chmod(tok, 0o644)
            with self.assertRaises(self.gws.GwsBridgeError):
                self.gws.load_standalone_oauth(tok)

            repo_dir = Path(td) / "repo"
            (repo_dir / ".git").mkdir(parents=True)
            with self.assertRaises(self.gws.GwsBridgeError):
                self.gws.save_standalone_oauth({"client_id": "a", "client_secret": "b", "refresh_token": "c"}, repo_dir / "gws.json")

    def test_mail_calendar_drive_and_otp_redaction(self) -> None:
        def fake_google(url: str, **_kw):
            if "messages?" in url:
                return {"messages": [{"id": "m1"}]}
            if "messages/m1" in url:
                return {"snippet": "Your verification code is 654321", "payload": {"headers": [{"name": "Subject", "value": "Alert"}]}}
            if "calendar/v3" in url:
                return {"items": [{"id": "e1", "summary": "Standup", "start": {"dateTime": "2026-12-27T09:00:00Z"}, "end": {"dateTime": "2026-12-27T09:30:00Z"}}]}
            if "drive/v3" in url:
                return {"files": [{"id": "f1", "name": "Spec.md", "mimeType": "text/markdown", "modifiedTime": "2026-12-27T00:00:00Z"}]}
            raise AssertionError(url)

        with mock.patch.object(self.gws, "_google_https_json", side_effect=fake_google):
            m = self.gws.rest_mail_query("tok", "in:inbox", 5)
            self.assertEqual(m["count"], 1)
            self.assertNotIn("654321", m["messages"][0]["snippet"])
            self.assertEqual(self.gws.rest_calendar_agenda("tok", 7)["count"], 1)
            self.assertEqual(self.gws.rest_drive_search("tok", "Spec", 5)["count"], 1)


if __name__ == "__main__":
    unittest.main()
