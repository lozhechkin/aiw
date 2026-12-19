from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import datetime
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = REPO_ROOT / "modules" / "finops-registry"
sys.path.insert(0, str(MODULE_DIR))

import registry_check as reg  # noqa: E402


class TestModuleFinopsRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.example_limits = MODULE_DIR / "limits-registry.example.yaml"
        self.example_tco = MODULE_DIR / "tco-registry.example.yaml"
        self.today = datetime.date(2026, 12, 19)

    def test_example_limits_registry_passes(self) -> None:
        data = reg.parse_simple_yaml(self.example_limits.read_text(encoding="utf-8"))
        self.assertEqual(reg.check_entries(data, self.today), [])

    def test_catches_invalid_quotes_columns_expiration_and_pending(self) -> None:
        bad = {
            "version": "1",
            "currency_note": "USD",
            "entries": [
                {
                    "id": "dup",
                    "provider": "p",
                    "kind": "api-price",
                    "item": "Model A (input)",
                    "value": "99",
                    "unit": "USD per 1M tokens",
                    "source": "http://insecure.example.invalid",
                    "checked": "2027-01-01",
                    "quote": "Model A | $3.00 / MTok | $15.00 / MTok",
                },
                {
                    "id": "dup",
                    "provider": "p",
                    "kind": "subscription-price",
                    "item": "Elided Plan",
                    "value": "20",
                    "unit": "USD / month",
                    "source": "https://pricing.example.invalid",
                    "checked": "2026-12-01",
                    "valid_until": "2026-12-01",
                    "quote": "Plan ... $20 / month",
                },
                {
                    "id": "pending-with-val",
                    "provider": "p",
                    "kind": "api-price",
                    "item": "Pending",
                    "value": "5",
                    "source": "https://pricing.example.invalid",
                    "checked": "2026-12-01",
                    "status": "pending",
                },
            ],
        }
        joined = "\n".join(reg.check_entries(bad, self.today))
        for expected in (
            "source must start with https://",
            "checked date is in the future",
            "multiple price cells in quote; column is required",
            "duplicate id",
            "elided quote (' ... ') requires note",
            "valid_until 2026-12-01 has passed",
            "pending entry must not carry value",
        ):
            self.assertIn(expected, joined)

    def test_tco_summary_and_cli_exit_codes(self) -> None:
        data = reg.parse_simple_yaml(self.example_tco.read_text(encoding="utf-8"))
        summary = reg.summarize_tco(data)
        self.assertEqual(summary["active_count"], 4)
        self.assertAlmostEqual(summary["monthly_total_usd"], 48.52, places=2)

        out_check, out_tco, err = io.StringIO(), io.StringIO(), io.StringIO()
        with redirect_stdout(out_check), redirect_stderr(err):
            rc_ok = reg.main(["check", str(self.example_limits), "--today", "2026-12-19"])
            rc_bad_date = reg.main(["check", str(self.example_limits), "--today", "not-a-date"])
        with redirect_stdout(out_tco), redirect_stderr(err):
            rc_tco = reg.main(["tco", str(self.example_tco), "--json"])
        self.assertEqual(rc_ok, 0)
        self.assertEqual(rc_tco, 0)
        self.assertEqual(rc_bad_date, 2)
        parsed = json.loads(out_tco.getvalue())
        self.assertEqual(parsed["active_count"], 4)

    def test_symlink_registry_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sym = Path(td) / "link.yaml"
            sym.symlink_to(self.example_limits)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = reg.main(["check", str(sym), "--today", "2026-12-19"])
            self.assertEqual(rc, 2)
            self.assertIn("refusing symlink", err.getvalue())


if __name__ == "__main__":
    unittest.main()
