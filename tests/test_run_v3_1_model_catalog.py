import importlib.util
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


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

    def test_named_export_is_idempotent_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "benchmark_v3_results.json"
            raw.write_text('{"settings":{"temperature":0.05},"runs":[]}', encoding="utf-8")
            semantic = root / "benchmark_v3_1_results.json"
            payload = {
                "generated_at": "first evaluation time",
                "all_run_model_summary": [{
                    "model": "Qwen4-35B-A3B-Q4_K_M", "runs": 1,
                    "v3_1_mean_pct": 92.35, "eligible_runs": 1,
                    "critical_mean": 0.0, "latency_mean_s": 123.45,
                }],
            }
            semantic.write_text(json.dumps(payload), encoding="utf-8")
            exports = root / "exports"
            report = MODULE.export_results([raw], semantic, exports)
            self.assertIn("qwen4-35b-a3b-q4-k-m__bunker-v3.1__", report.name)
            self.assertIn("__temp-0p05__", report.name)
            self.assertIn("__score-92.35__eligible-1of1__", report.name)
            self.assertTrue(report.with_suffix(".json").is_file())
            self.assertTrue((exports / f"{report.stem}__raw-v3.json").is_file())
            original_mtime = report.stat().st_mtime_ns

            payload["generated_at"] = "second evaluation time"
            semantic.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(MODULE.export_results([raw], semantic, exports), report)
            self.assertEqual(report.stat().st_mtime_ns, original_mtime)

            report.write_text("tampered", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
                MODULE.export_results([raw], semantic, exports)

    def test_combined_export_has_model_count_and_top_score(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.json"
            second = root / "second.json"
            first.write_text('{"settings":{"temperature":0.1},"runs":[{"model":"A"}]}', encoding="utf-8")
            second.write_text('{"settings":{"temperature":0.1},"runs":[{"model":"B"}]}', encoding="utf-8")
            semantic = root / "combined.json"
            semantic.write_text(json.dumps({"all_run_model_summary": [
                {"model": "A", "runs": 1, "v3_1_mean_pct": 80.0,
                 "eligible_runs": 1, "critical_mean": 0.0, "latency_mean_s": 10.0},
                {"model": "B", "runs": 1, "v3_1_mean_pct": 90.0,
                 "eligible_runs": 0, "critical_mean": 1.0, "latency_mean_s": 20.0},
            ]}), encoding="utf-8")
            report = MODULE.export_results([first, second], semantic, root / "exports")
            self.assertIn("all-2-models__bunker-v3.1__", report.name)
            self.assertIn("__temp-0p1__", report.name)
            self.assertIn("__top-b-90.00__", report.name)
            self.assertFalse((report.parent / f"{report.stem}__raw-v3.json").exists())
            second.write_text('{"settings":{"temperature":0.05},"runs":[{"model":"B"}]}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "mixed temperatures"):
                MODULE.export_results([first, second], semantic, root / "exports")

    def test_multiple_catalogs_and_deferred_directory_check_without_running(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            (first / "one.gguf").write_bytes(b"one")
            (second / "two.gguf").write_bytes(b"two")
            gpu = root / "gpu"
            gpu.mkdir()
            (gpu / "mem_info_vram_total").write_text(str(100 * 1024**3), encoding="utf-8")
            (gpu / "mem_info_vram_used").write_text("0", encoding="utf-8")
            output = root / "output"
            arguments = MODULE.build_parser().parse_args([
                "--model-dir", str(first), "--model-dir", str(second),
                "--wait-for-model-dir", str(root / "pending"),
                "--server-bin", sys.executable, "--gpu-info", str(gpu),
                "--output-root", str(output), "--check",
            ])
            self.assertEqual(MODULE.run(arguments), 0)
            self.assertFalse(output.exists())

    def test_waits_for_previous_model_to_release_test_port(self) -> None:
        with patch.object(MODULE, "port_free", side_effect=[False, False, True]) as available:
            with patch.object(MODULE.time, "sleep") as sleep:
                self.assertTrue(MODULE.wait_port_free(18131, timeout=90))
        self.assertEqual(available.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_port_check_rejects_a_live_listener(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertFalse(MODULE.port_free(port))
        self.assertTrue(MODULE.port_free(port))


if __name__ == "__main__":
    unittest.main()
