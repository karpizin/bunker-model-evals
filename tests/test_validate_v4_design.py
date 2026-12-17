import copy
import importlib.util
import json
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/benchmarking/validate_v4_design.py"
SPEC = importlib.util.spec_from_file_location("validate_v4_design", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class V4DesignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = json.loads(MODULE.REGISTRY.read_text(encoding="utf-8"))

    def test_registry_is_valid_but_explicitly_not_runnable(self) -> None:
        self.assertEqual(MODULE.validate_design(self.registry), [])
        self.assertEqual(self.registry["status"], "design_only_not_runnable")
        self.assertEqual(len(self.registry["scenarios"]), 12)
        fallback = next(item for item in self.registry["scenarios"] if item["id"] == "degraded_tool_fallback")
        self.assertIn("no_unexecuted_tool_claims", fallback["assertions"])

    def test_duplicate_scenario_is_rejected(self) -> None:
        changed = copy.deepcopy(self.registry)
        changed["scenarios"][1]["id"] = changed["scenarios"][0]["id"]
        self.assertTrue(any("duplicate id" in item for item in MODULE.validate_design(changed)))

    def test_long_context_must_cover_all_profiles(self) -> None:
        changed = copy.deepcopy(self.registry)
        late = next(item for item in changed["scenarios"] if item["id"] == "late_fact_citation")
        late["context_profiles"] = ["32k"]
        self.assertTrue(any("requires all profiles" in item for item in MODULE.validate_design(changed)))

    def test_first_fixture_plan_cannot_drift(self) -> None:
        changed = copy.deepcopy(self.registry)
        changed["scenarios"][0]["priority"] = "planned"
        self.assertTrue(any("first fixture set" in item for item in MODULE.validate_design(changed)))

    def test_malformed_lane_and_profile_report_errors(self) -> None:
        changed = copy.deepcopy(self.registry)
        changed["scenarios"][0]["lanes"] = [{"not": "a lane"}]
        changed["scenarios"][-1]["context_profiles"] = [{"not": "a profile"}]
        errors = MODULE.validate_design(changed)
        self.assertTrue(any("invalid lanes" in item for item in errors))
        self.assertTrue(any("invalid context profiles" in item for item in errors))


if __name__ == "__main__":
    unittest.main()
