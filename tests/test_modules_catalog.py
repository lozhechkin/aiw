from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = REPO_ROOT / "catalog" / "modules.json"

REQUIRED_MODULE_FIELDS = (
    "id",
    "name",
    "summary",
    "user_problem",
    "demonstrable_outcome",
    "horizon",
    "status",
    "maturity",
    "running_in_founder_workspace",
    "founder_notes",
    "founder_section_anchor",
    "dependencies",
    "runtime_requirements",
    "infrastructure_requirements",
    "supported_platforms",
    "code_path",
    "code_url",
    "docs_url",
    "discussions_url",
    "issues_url",
    "install_commands",
    "last_verified",
)

VALID_HORIZONS = {"available_today", "coming_next", "on_the_horizon"}
VALID_STATUSES = {"available", "planned_next", "planned_horizon", "research"}
VALID_MATURITIES = {"ga", "beta", "design", "concept"}
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RELEASE_ETA_RE = re.compile(r"\b(?:Q[1-4]\s*20\d\d|ETA\s*[:=]\s*20\d\d)\b", re.IGNORECASE)


class ModulesCatalogTests(unittest.TestCase):
    def test_catalog_schema_integrity_and_repo_parity(self) -> None:
        self.assertTrue(CATALOG_PATH.is_file(), f"Missing module catalog: {CATALOG_PATH}")
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data.get("schema"), "aiwa-modules-catalog-v1")
        self.assertRegex(data.get("last_verified", ""), ISO_DATE_RE)

        modules = data.get("modules")
        self.assertIsInstance(modules, list)
        self.assertGreaterEqual(len(modules), 14)

        by_id: dict[str, dict] = {}
        for mod in modules:
            for field in REQUIRED_MODULE_FIELDS:
                self.assertIn(field, mod, f"Missing field {field!r} in module {mod.get('id')!r}")
            mid = mod["id"]
            self.assertNotIn(mid, by_id, f"Duplicate module id: {mid}")
            by_id[mid] = mod

            self.assertIn(mod["horizon"], VALID_HORIZONS)
            self.assertIn(mod["status"], VALID_STATUSES)
            self.assertIn(mod["maturity"], VALID_MATURITIES)
            self.assertIsInstance(mod["running_in_founder_workspace"], bool)
            self.assertRegex(mod["last_verified"], ISO_DATE_RE)

            # No fabricated calendar ETAs (Q1 2027, etc.)
            for text_field in ("summary", "user_problem", "demonstrable_outcome", "founder_notes"):
                self.assertIsNone(
                    RELEASE_ETA_RE.search(mod[text_field]),
                    f"Unverified release ETA in {mid}.{text_field}",
                )

            # Every available module must map to a real path in this repository and have install commands
            if mod["status"] == "available":
                self.assertEqual(mod["horizon"], "available_today")
                self.assertIsInstance(mod["code_path"], str)
                self.assertTrue(
                    (REPO_ROOT / mod["code_path"]).exists(),
                    f"Available module {mid} points to missing path {mod['code_path']!r}",
                )
                self.assertTrue(mod["install_commands"], f"Available module {mid} missing install_commands")
            else:
                self.assertIn(mod["horizon"], {"coming_next", "on_the_horizon"})
                self.assertIsNone(mod["code_path"], f"Non-available module {mid} must have code_path=null")
                self.assertEqual(mod["install_commands"], [], f"Non-available module {mid} must not ship install commands")

            # Research items must never claim to run in founder's workspace
            if mod["status"] == "research":
                self.assertFalse(mod["running_in_founder_workspace"])

        # Every dependency must reference an existing module ID
        for mid, mod in by_id.items():
            for dep in mod["dependencies"]:
                self.assertIn(dep, by_id, f"Unknown dependency {dep!r} in module {mid}")

        # Every directory under modules/ must be represented in catalog/modules.json
        repo_module_dirs = {
            f"modules/{p.name}"
            for p in (REPO_ROOT / "modules").iterdir()
            if p.is_dir() and not p.name.startswith(".")
        }
        catalog_module_dirs = {
            mod["code_path"]
            for mod in modules
            if isinstance(mod["code_path"], str) and mod["code_path"].startswith("modules/")
        }
        self.assertEqual(repo_module_dirs, catalog_module_dirs, "Drift between modules/ dirs and catalog/modules.json")

        # Validate presets and scenarios reference real module IDs and honest statuses
        presets = data.get("presets", [])
        self.assertEqual(len(presets), 6)
        preset_ids = {p["id"] for p in presets}
        for preset in presets:
            for mid in preset["modules"]:
                self.assertIn(mid, by_id)
                self.assertEqual(by_id[mid]["status"], "available", f"Preset {preset['id']} lists non-available {mid} in modules")
            for mid in preset["upcoming_modules"]:
                self.assertIn(mid, by_id)
                self.assertNotEqual(by_id[mid]["status"], "available")

        scenarios = data.get("scenarios", [])
        self.assertEqual(len(scenarios), 8)
        for sc in scenarios:
            self.assertIn(sc["preset_id"], preset_ids)
            for mid in sc["modules"]:
                self.assertIn(mid, by_id)
            for mid in sc["upcoming_modules"]:
                self.assertIn(mid, by_id)


if __name__ == "__main__":
    unittest.main()
