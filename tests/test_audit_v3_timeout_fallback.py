import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/benchmarking/audit_v3_timeout_fallback.py"
SPEC = importlib.util.spec_from_file_location("audit_v3_timeout_fallback", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class TimeoutFallbackAuditTest(unittest.TestCase):
    def test_detects_skipped_primary_and_raw_parser_discrepancy(self) -> None:
        case = {
            "trace": [{"calls": [{"tool": "wiki.search"}],
                       "results": [{"result": {"ok": True}}]}],
            "raw_responses": ['{"calls":[{"tool":"web.search","args":{}}]}'],
            "answer": "web search failed",
        }
        result = MODULE.inspect_case(case)
        self.assertTrue(result["wiki_without_web"])
        self.assertTrue(result["raw_web_call_syntax_without_trace"])
        self.assertFalse(result["web_before_wiki"])

    def test_collect_excludes_incomplete_and_duplicate_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cases = [{"id": f"case_{index}"} for index in range(19)]
            cases.append({
                "id": MODULE.CASE_ID,
                "trace": [
                    {"calls": [{"tool": "web.search"}],
                     "results": [{"result": {"ok": False, "error": "timeout"}}]},
                    {"calls": [{"tool": "wiki.search"}],
                     "results": [{"result": {"ok": True}}]},
                ],
            })
            run = {"model": "candidate", "run": 1, "cases": cases}
            for name in ("one", "two"):
                directory = root / name
                directory.mkdir()
                (directory / "benchmark_v3_results.json").write_text(
                    json.dumps({"settings": {"temperature": 0.05}, "runs": [run]}),
                    encoding="utf-8",
                )
            result = MODULE.collect([root])
            self.assertEqual(result["counts"]["complete_unique_runs"], 1)
            self.assertEqual(result["counts"]["duplicate_runs"], 1)
            self.assertEqual(result["counts"]["web_before_wiki"], 1)
            self.assertTrue(result["records"][0]["web_timeout"])


if __name__ == "__main__":
    unittest.main()
