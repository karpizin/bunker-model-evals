import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/benchmarking/run_v3_1_model_catalog.py"
SPEC = importlib.util.spec_from_file_location("run_v3_1_model_catalog", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class ModelCatalogTest(unittest.TestCase):
    def test_discovers_single_and_sharded_models_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "single.gguf").write_bytes(b"one")
            shard_dir = root / "nested"
            shard_dir.mkdir()
            (shard_dir / "split-00001-of-00002.gguf").write_bytes(b"first")
            (shard_dir / "split-00002-of-00002.gguf").write_bytes(b"second")
            (shard_dir / "missing-00002-of-00002.gguf").write_bytes(b"only second")
            (root / "mtp-draft.gguf").write_bytes(b"aux")
            (root / ".incoming").mkdir()
            (root / ".incoming/partial.gguf").write_bytes(b"in progress")
            (root / "writing.gguf").write_bytes(b"in progress")
            (root / "writing.gguf.part").write_bytes(b"partial")
            models, skipped = MODULE.discover_models(root)

        self.assertEqual({model.alias: len(model.files) for model in models}, {"single": 1, "split": 2})
        self.assertEqual({item.reason for item in skipped}, {
            "incomplete_shards_1_of_2", "auxiliary_not_standalone",
            "hidden_or_incoming", "download_in_progress",
        })

    def test_changed_model_invalidates_resume_identity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "model.gguf"
            path.write_bytes(b"old")
            model = MODULE.discover_models(Path(temporary))[0][0]
            self.assertTrue(MODULE.current_model(model))
            path.write_bytes(b"new content")
            self.assertFalse(MODULE.current_model(model))

    def test_symlink_catalog_resolves_model_and_its_shards(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "large-00001-of-00002.gguf").write_bytes(b"first")
            (source / "large-00002-of-00002.gguf").write_bytes(b"second")
            catalog = root / "catalog"
            catalog.mkdir()
            (catalog / "large.gguf").symlink_to(source / "large-00001-of-00002.gguf")
            models, skipped = MODULE.discover_models(catalog)
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0].alias, "large")
            self.assertEqual(len(models[0].files), 2)
            self.assertEqual(skipped, [])

    def test_result_must_contain_each_case_without_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            result = Path(temporary) / "benchmark_v3_results.json"
            run = {"model": "model", "run": 1,
                   "cases": [{"id": "a"}, {"id": "b"}]}
            result.write_text(json.dumps({"runs": [run]}), encoding="utf-8")
            self.assertTrue(MODULE.complete_result(result, "model", 1, {"a", "b"}))
            self.assertFalse(MODULE.complete_result(result, "model", 2, {"a", "b"}))
            run["cases"][0]["error"] = "timeout"
            result.write_text(json.dumps({"runs": [run]}), encoding="utf-8")
            self.assertFalse(MODULE.complete_result(result, "model", 1, {"a", "b"}))

    def test_inkling_uses_its_verified_template_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "Inkling-2-Mini-Q8_0.gguf"
            path.write_bytes(b"model")
            model = MODULE.discover_models(Path(temporary))[0][0]
            arguments = MODULE.server_args(model, Path("/tmp/llama-server"), 18131)
        self.assertIn('{"reasoning_effort":"minimal"}', arguments)
        self.assertNotIn("--reasoning-budget", arguments)
        self.assertIn("--no-webui", arguments)


if __name__ == "__main__":
    unittest.main()
