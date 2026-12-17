#!/usr/bin/env python3
"""Run the unchanged 20-case benchmark and v3.1 rescore over a GGUF directory."""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO


SCRIPT_DIR = Path(__file__).resolve().parent
SUITE = SCRIPT_DIR / "corpora/bunker_benchmark_v3.json"
RUBRIC = SCRIPT_DIR / "corpora/bunker_benchmark_v3_1_semantic_rubric.json"
RUNNER = SCRIPT_DIR / "bunker_benchmark_v3.py"
RESCORER = SCRIPT_DIR / "rescore_bunker_benchmark_v3.py"
NORMALIZER = SCRIPT_DIR / "tool_call_normalizer.py"
DEFAULT_WORK = Path.home() / "bunker-data/benchmarks/bunker-v3-1-dec17-fresh-models"
PART = re.compile(r"^(?P<base>.+)-(?P<number>\d{5})-of-(?P<total>\d{5})$", re.I)
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class Model:
    alias: str
    files: tuple[Path, ...]
    size: int
    fingerprint: str
    slug: str
    profile: str


@dataclass(frozen=True)
class Skipped:
    path: Path
    reason: str


def _auxiliary(path: Path) -> bool:
    name = path.name.lower()
    parts = {part.lower() for part in path.parts}
    return (
        name.startswith(("mtp-", "mmproj-", "draft-", "dflash-", "all-minilm"))
        or "mmproj" in name
        or "mtp-assistant-ultralight" in name
        or "atomic-gemma4-assistants" in parts
    )


def _file_problem(path: Path) -> str | None:
    if not path.is_file():
        return "missing_or_nonfile"
    if not path.stat().st_size:
        return "empty_file"
    if any(path.with_name(path.name + suffix).exists() for suffix in (".part", ".aria2", ".partial", ".tmp")):
        return "download_in_progress"
    return None


def _identity(files: tuple[Path, ...]) -> str:
    parts = [(str(path.resolve()), path.stat().st_size, path.stat().st_mtime_ns) for path in files]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:12]


def discover_models(root: Path) -> tuple[list[Model], list[Skipped]]:
    """Group GGUF shards, excluding auxiliaries and incomplete downloads."""
    if not root.is_dir():
        raise ValueError(f"Model directory does not exist: {root}")
    candidates: list[tuple[str, tuple[Path, ...]]] = []
    skipped: list[Skipped] = []
    groups: dict[tuple[Path, str, int], dict[int, Path]] = {}
    seen_targets: set[Path] = set()
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() != ".gguf":
            continue
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            skipped.append(Skipped(path, "hidden_or_incoming"))
            continue
        try:
            actual = path.resolve(strict=True)
        except OSError:
            skipped.append(Skipped(path, "missing_or_nonfile"))
            continue
        if any(part.startswith(".incoming") for part in actual.parts):
            skipped.append(Skipped(path, "hidden_or_incoming"))
            continue
        if _auxiliary(path) or _auxiliary(actual):
            skipped.append(Skipped(path, "auxiliary_not_standalone"))
            continue
        if actual in seen_targets:
            skipped.append(Skipped(path, "duplicate_target"))
            continue
        seen_targets.add(actual)
        match = PART.fullmatch(actual.stem)
        if match:
            number, total = int(match["number"]), int(match["total"])
            if not 1 <= number <= total <= 99999:
                skipped.append(Skipped(path, "invalid_shard_number"))
                continue
            groups.setdefault((actual.parent, match["base"], total), {})[number] = actual
        else:
            candidates.append((actual.stem, (actual,)))
    for (directory, base, total), shards in sorted(groups.items()):
        first = directory / f"{base}-00001-of-{total:05d}.gguf"
        files = tuple(shards.get(index, directory / f"{base}-{index:05d}-of-{total:05d}.gguf")
                      for index in range(1, total + 1))
        if any(_file_problem(path) for path in files):
            skipped.append(Skipped(first, f"incomplete_shards_{len(shards)}_of_{total}"))
            continue
        candidates.append((base, files))

    valid: list[tuple[str, tuple[Path, ...]]] = []
    for name, files in candidates:
        problem = next((reason for path in files if (reason := _file_problem(path))), None)
        if problem:
            skipped.append(Skipped(files[0], problem))
        else:
            valid.append((name, files))

    name_counts: dict[str, int] = {}
    for name, _ in valid:
        name_counts[name] = name_counts.get(name, 0) + 1
    models: list[Model] = []
    for name, files in sorted(valid, key=lambda item: str(item[1][0])):
        fingerprint = _identity(files)
        alias = f"{name} [{fingerprint[:8]}]" if name_counts[name] > 1 else name
        slug_name = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64] or "model"
        models.append(Model(
            alias=alias,
            files=files,
            size=sum(path.stat().st_size for path in files),
            fingerprint=fingerprint,
            slug=f"{slug_name}-{fingerprint}",
            profile="inkling_minimal" if "inkling" in name.lower() else "thinking_off",
        ))
    return models, skipped


def current_model(model: Model) -> bool:
    try:
        return all(_file_problem(path) is None for path in model.files) and _identity(model.files) == model.fingerprint
    except OSError:
        return False


def complete_result(path: Path, alias: str, runs: int, case_ids: set[str]) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        found = {int(run["run"]): run for run in payload["runs"] if run.get("model") == alias}
        for index in range(1, runs + 1):
            cases = found[index]["cases"]
            if len(cases) != len(case_ids) or {case.get("id") for case in cases} != case_ids:
                return False
            if any(case.get("error") for case in cases):
                return False
        return True
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False


def validate_suite() -> tuple[set[str], str]:
    for path in (SUITE, RUBRIC, RUNNER, RESCORER, NORMALIZER):
        if not path.is_file():
            raise ValueError(f"Missing benchmark file: {path}")
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    rubric = json.loads(RUBRIC.read_text(encoding="utf-8"))
    case_ids = {case["id"] for case in suite["cases"]}
    if len(case_ids) != 20 or rubric["base_suite_id"] != suite["suite_id"]:
        raise ValueError("Expected the original 20-case suite and matching v3.1 rubric")
    subprocess.run([sys.executable, str(RUNNER), "--suite", str(SUITE), "--validate-only"], check=True)
    signature = hashlib.sha256(b"".join(path.read_bytes() for path in (SUITE, RUNNER, NORMALIZER))).hexdigest()[:12]
    return case_ids, signature


def gpu_free_bytes(gpu_info: Path) -> int:
    total = int((gpu_info / "mem_info_vram_total").read_text().strip())
    used = int((gpu_info / "mem_info_vram_used").read_text().strip())
    return total - used


def port_free(port: int) -> bool:
    import socket

    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def wait_port_free(port: int, timeout: int = 90) -> bool:
    deadline = time.monotonic() + timeout
    while not port_free(port):
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)
    return True


def server_args(model: Model, binary: Path, port: int) -> list[str]:
    args = [str(binary), "--model", str(model.files[0]), "--alias", model.alias,
            "--host", "127.0.0.1", "--port", str(port), "--ctx-size", "32768",
            "--parallel", "1", "--device", "Vulkan0", "--gpu-layers", "all",
            "--fit", "off", "--flash-attn", "on", "--batch-size", "1024",
            "--ubatch-size", "512", "--cont-batching", "--jinja"]
    if model.profile == "inkling_minimal":
        args += ["--chat-template-kwargs", '{"reasoning_effort":"minimal"}', "--reasoning", "auto"]
    else:
        args += ["--chat-template-kwargs", '{"enable_thinking":false}',
                 "--reasoning", "off", "--reasoning-budget", "0"]
    return args + ["--no-webui", "--no-webui-mcp-proxy"]


def ready(proc: subprocess.Popen[bytes], port: int, alias: str, timeout: int = 1200) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with OPENER.open(f"http://127.0.0.1:{port}/health", timeout=3) as response:
                if response.status != 200:
                    raise ValueError("server not healthy")
            with OPENER.open(f"http://127.0.0.1:{port}/v1/models", timeout=5) as response:
                payload = json.load(response)
            if any(item.get("id") == alias for item in payload.get("data", [])):
                return True
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(2)
    return False


def stop_server(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def run_logged(command: list[str], log_path: Path) -> bool:
    with log_path.open("w", encoding="utf-8") as log:
        return subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False).returncode == 0


def _readable_slug(value: str, limit: int = 56) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:limit].rstrip("-") or "model"


def _temperature_token(value: float) -> str:
    return str(value).replace(".", "p")


def _publish_immutable(path: Path, content: bytes) -> None:
    """Atomically create an artifact; an existing different artifact is an error."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".export-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError(f"Existing result differs; refusing to overwrite: {path}")
    finally:
        Path(temporary).unlink(missing_ok=True)


def export_results(raw_paths: list[Path], semantic_path: Path, export_dir: Path) -> Path:
    """Freeze a scored result with a content-derived, human-readable filename."""
    scored = json.loads(semantic_path.read_text(encoding="utf-8"))
    rows = scored.get("all_run_model_summary", [])
    if not rows or len(rows) != len(raw_paths):
        raise ValueError(f"Expected one v3.1 summary per model in {semantic_path}")
    raw_contents = [path.read_bytes() for path in raw_paths]
    raw_hashes = [hashlib.sha256(content).hexdigest() for content in raw_contents]
    temperatures = {float(json.loads(content)["settings"]["temperature"]) for content in raw_contents}
    if len(temperatures) != 1:
        raise ValueError("Cannot export a combined result with mixed temperatures")
    temperature = temperatures.pop()
    rubric_hash = hashlib.sha256(RUBRIC.read_bytes()).hexdigest()
    rescorer_hash = hashlib.sha256(RESCORER.read_bytes()).hexdigest()
    source_completed = datetime.fromtimestamp(
        max(path.stat().st_mtime for path in raw_paths), timezone.utc
    ).isoformat(timespec="seconds")
    identity = {"raw_sha256": raw_hashes, "rubric_sha256": rubric_hash,
                "rescorer_sha256": rescorer_hash, "temperature": temperature}
    artifact_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]
    if len(rows) == 1:
        row = rows[0]
        label = _readable_slug(row["model"])
        outcome = (f"score-{row['v3_1_mean_pct']:.2f}"
                   f"__eligible-{row['eligible_runs']}of{row['runs']}")
    else:
        leader = max(rows, key=lambda row: row["v3_1_mean_pct"])
        label = f"all-{len(rows)}-models"
        outcome = f"top-{_readable_slug(leader['model'], 28)}-{leader['v3_1_mean_pct']:.2f}"
    stem = (f"{label}__bunker-v3.1__{source_completed[:10]}"
            f"__temp-{_temperature_token(temperature)}__{outcome}__{artifact_id}")
    scored.pop("generated_at", None)
    scored["export"] = {**identity, "source_completed_at_utc": source_completed,
                        "raw_result_paths": [str(path) for path in raw_paths]}
    json_content = (json.dumps(scored, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    lines = ["# Bunker Benchmark v3.1", "", f"Source completed (UTC): `{source_completed}`",
             f"Temperature: `{temperature}`",
             f"Models: **{len(rows)}**", "", "| Model | Runs | v3.1 score | Eligible | Critical failures | Mean latency |",
             "|---|---:|---:|---:|---:|---:|"]
    for row in rows:
        lines.append(f"| `{row['model']}` | {row['runs']} | {row['v3_1_mean_pct']:.2f}% | "
                     f"{row['eligible_runs']}/{row['runs']} | {row['critical_mean']:.2f} | "
                     f"{row['latency_mean_s']:.2f} s |")
    lines += ["", "The score is quality, not throughput. See the JSON for per-case checks; "
              "the raw v3 JSON keeps full answers and traces.", ""]
    markdown_content = "\n".join(lines).encode()
    _publish_immutable(export_dir / f"{stem}.json", json_content)
    _publish_immutable(export_dir / f"{stem}.md", markdown_content)
    if len(raw_contents) == 1:
        _publish_immutable(export_dir / f"{stem}__raw-v3.json", raw_contents[0])
    return export_dir / f"{stem}.md"


def _record(writer: csv.writer, file: TextIO, model: str, state: str, detail: str) -> None:
    row = [datetime.now(timezone.utc).isoformat(timespec="seconds"), model, state, detail]
    writer.writerow(row)
    file.flush()
    print("\t".join(row), flush=True)


def run(args: argparse.Namespace) -> int:
    roots = [path.expanduser().resolve() for path in args.model_dir]
    pending_dirs = [path.expanduser().resolve() for path in args.wait_for_model_dir]
    models: list[Model] = []
    skipped: list[Skipped] = []
    for root in roots:
        discovered, ignored = discover_models(root)
        for model in discovered:
            if any(model.files == existing.files for existing in models):
                skipped.append(Skipped(model.files[0], "duplicate_model"))
                continue
            if any(model.alias == existing.alias for existing in models):
                model = replace(model, alias=f"{model.alias} [{model.fingerprint[:8]}]")
            models.append(model)
        skipped.extend(ignored)
    for item in skipped:
        print(f"SKIP\t{item.reason}\t{item.path}")
    for model in models:
        print(f"MODEL\t{model.alias}\t{model.size}\t{model.files[0]}")
    for path in pending_dirs:
        print(f"WAIT\t{path}")
    if args.list:
        return 0
    if not models and not pending_dirs:
        print("No complete standalone GGUF models found", file=sys.stderr)
        return 2
    case_ids, suite_signature = validate_suite()
    if not args.server_bin.is_file() or not os.access(args.server_bin, os.X_OK):
        raise ValueError(f"Missing llama-server executable: {args.server_bin}")
    gpu_free_bytes(args.gpu_info)
    if args.check:
        free = gpu_free_bytes(args.gpu_info)
        feasible = sum(model.size + args.vram_margin_gib * 1024**3 <= free for model in models)
        print(f"Discovered {len(models)} complete model(s); {feasible} fit current GPU headroom; "
              f"{len(pending_dirs)} pending directorie(s); {len(skipped)} skipped file(s)")
        return 0

    output = args.output_root.expanduser().resolve()
    export_dir = (args.export_dir or output / "exports").expanduser().resolve()
    (output / "logs").mkdir(parents=True, exist_ok=True)
    lock = (output / "queue.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Benchmark queue is already running", file=sys.stderr)
        return 3

    status_path = output / "status.tsv"
    completed: list[Path] = []
    failures = 0
    manifest = {
        "model_dirs": [str(path) for path in roots],
        "wait_for_model_dirs": [str(path) for path in pending_dirs],
        "suite_signature": suite_signature, "temperature": args.temperature,
        "suite": str(SUITE), "rubric": str(RUBRIC), "runs": args.runs,
        "models": [{"alias": item.alias, "files": [str(path) for path in item.files],
                    "bytes": item.size, "fingerprint": item.fingerprint,
                    "profile": item.profile} for item in models],
        "skipped": [{"path": str(item.path), "reason": item.reason} for item in skipped],
    }
    (output / "catalog_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    with status_path.open("a", encoding="utf-8", newline="") as status:
        writer = csv.writer(status, delimiter="\t")
        if status.tell() == 0:
            writer.writerow(["timestamp", "model", "status", "detail"])
        for item in skipped:
            _record(writer, status, str(item.path), "skipped", item.reason)
        index = 0
        while index < len(models) or pending_dirs:
            if index == len(models):
                pending = pending_dirs.pop(0)
                _record(writer, status, "queue", "waiting_for_models", str(pending))
                deadline = time.monotonic() + args.wait_seconds
                while True:
                    if pending.is_dir():
                        discovered, ignored = discover_models(pending)
                        if discovered:
                            for item in ignored:
                                skipped.append(item)
                                _record(writer, status, str(item.path), "skipped", item.reason)
                            for item in discovered:
                                if any(item.files == existing.files for existing in models):
                                    skipped.append(Skipped(item.files[0], "duplicate_model"))
                                    continue
                                if any(item.alias == existing.alias for existing in models):
                                    item = replace(item, alias=f"{item.alias} [{item.fingerprint[:8]}]")
                                models.append(item)
                            break
                    if time.monotonic() >= deadline:
                        _record(writer, status, "queue", "wait_timeout", str(pending))
                        failures += 1
                        break
                    time.sleep(15)
                continue
            model = models[index]
            index += 1
            run_id = (f"v3-1-temp-{_temperature_token(args.temperature)}-"
                      f"{model.slug}-{suite_signature}-{args.run_tag}")
            result_dir = output / run_id
            result_path = result_dir / "benchmark_v3_results.json"
            semantic_json = result_dir / "benchmark_v3_1_results.json"
            semantic_md = result_dir / "benchmark_v3_1_report.md"
            if not complete_result(result_path, model.alias, args.runs, case_ids):
                if not current_model(model):
                    _record(writer, status, model.alias, "changed_during_scan", str(model.files[0]))
                    failures += 1
                    continue
                free = gpu_free_bytes(args.gpu_info)
                need = model.size + args.vram_margin_gib * 1024**3
                if free < need:
                    _record(writer, status, model.alias, "insufficient_vram", f"free={free} required={need}")
                    failures += 1
                    continue
                if not wait_port_free(args.port):
                    _record(writer, status, model.alias, "port_busy", str(args.port))
                    failures += 1
                    continue
                server_log = output / "logs" / f"{model.slug}.server.log"
                proc: subprocess.Popen[bytes] | None = None
                try:
                    with server_log.open("w", encoding="utf-8") as log:
                        proc = subprocess.Popen(server_args(model, args.server_bin, args.port),
                                                stdout=log, stderr=subprocess.STDOUT)
                        _record(writer, status, model.alias, "loading", str(server_log))
                        if not ready(proc, args.port, model.alias):
                            _record(writer, status, model.alias, "load_failed", str(server_log))
                            failures += 1
                            continue
                        bench_log = output / "logs" / f"{model.slug}.benchmark.log"
                        _record(writer, status, model.alias, "benchmarking", run_id)
                        command = [sys.executable, str(RUNNER), "--suite", str(SUITE),
                                   "--api-url", f"http://127.0.0.1:{args.port}/v1/chat/completions",
                                   "--model", model.alias, "--runs", str(args.runs),
                                   "--temperature", str(args.temperature), "--max-tokens", "8192",
                                   "--case-timeout", "600", "--output-dir", str(output),
                                   "--run-id", run_id, "--resume"]
                        if not run_logged(command, bench_log):
                            _record(writer, status, model.alias, "runner_failed", str(bench_log))
                            failures += 1
                            continue
                except (OSError, ValueError) as error:
                    _record(writer, status, model.alias, "execution_failed", str(error))
                    failures += 1
                    continue
                finally:
                    if proc is not None:
                        stop_server(proc)
            else:
                _record(writer, status, model.alias, "resume", "complete 20-case result")

            if not complete_result(result_path, model.alias, args.runs, case_ids):
                _record(writer, status, model.alias, "incomplete", str(result_path))
                failures += 1
                continue
            rescore_log = output / "logs" / f"{model.slug}.rescore.log"
            if run_logged([sys.executable, str(RESCORER), "--suite", str(SUITE),
                           "--rubric", str(RUBRIC), "--input", str(result_path),
                           "--output-json", str(semantic_json), "--output-report", str(semantic_md)], rescore_log):
                try:
                    exported = export_results([result_path], semantic_json, export_dir)
                    _record(writer, status, model.alias, "complete", str(exported))
                    completed.append(result_path)
                except (OSError, ValueError, KeyError) as error:
                    _record(writer, status, model.alias, "export_failed", str(error))
                    failures += 1
            else:
                _record(writer, status, model.alias, "rescore_failed", str(rescore_log))
                failures += 1

        manifest["models"] = [{"alias": item.alias, "files": [str(path) for path in item.files],
                               "bytes": item.size, "fingerprint": item.fingerprint,
                               "profile": item.profile} for item in models]
        manifest["skipped"] = [{"path": str(item.path), "reason": item.reason} for item in skipped]
        (output / "catalog_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if completed:
            combined_log = output / "logs/combined.rescore.log"
            command = [sys.executable, str(RESCORER), "--suite", str(SUITE), "--rubric", str(RUBRIC)]
            for path in completed:
                command += ["--input", str(path)]
            command += ["--output-json", str(output / "combined_v3_1_results.json"),
                        "--output-report", str(output / "combined_v3_1_report.md")]
            if run_logged(command, combined_log):
                try:
                    exported = export_results(completed, output / "combined_v3_1_results.json", export_dir)
                    _record(writer, status, "queue", "ranking", str(exported))
                except (OSError, ValueError, KeyError) as error:
                    _record(writer, status, "queue", "export_failed", str(error))
                    failures += 1
            else:
                _record(writer, status, "queue", "ranking_failed", str(combined_log))
                failures += 1
        _record(writer, status, "queue", "finished", f"failures={failures}; models={len(models)}")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=("Run directories keep mutable resume files. Completed results are copied to "
                "immutable, score-named exports; no GitHub or website publication is automatic."),
    )
    parser.add_argument("--model-dir", type=Path, action="append", required=True,
                        help="Directory to scan recursively; repeat for several catalogs")
    parser.add_argument("--wait-for-model-dir", type=Path, action="append", default=[],
                        help="Directory that will appear after a transfer; scanned after ready catalogs")
    parser.add_argument("--wait-seconds", type=int, default=10800,
                        help="Maximum wait per deferred directory (default: 10800 seconds)")
    parser.add_argument("--list", action="store_true", help="Show discovered and skipped files without running")
    parser.add_argument("--check", action="store_true", help="Validate catalog, suite, runtime and GPU without running")
    parser.add_argument("--runs", type=int, default=int(os.environ.get("RUNS", "1")))
    parser.add_argument("--temperature", type=float, default=0.05,
                        help="Sampling temperature; stored separately by run and export (default: 0.05)")
    parser.add_argument(
        "--run-tag", default=datetime.now(timezone.utc).strftime("%Y%m%d"),
        help="Run identity; defaults to today's UTC date. Set a new tag for another independent run today.",
    )
    parser.add_argument("--output-root", type=Path, default=DEFAULT_WORK / "v3-1-results")
    parser.add_argument("--export-dir", type=Path, help="Immutable named result files (default: OUTPUT_ROOT/exports)")
    parser.add_argument("--server-bin", type=Path, default=DEFAULT_WORK / "runtime/llama-server")
    parser.add_argument("--gpu-info", type=Path, default=Path("/sys/class/drm/card1/device"))
    parser.add_argument("--port", type=int, default=18131)
    parser.add_argument("--vram-margin-gib", type=int, default=8)
    return parser


if __name__ == "__main__":
    arguments = build_parser().parse_args()
    if (arguments.runs < 1 or arguments.vram_margin_gib < 0 or arguments.wait_seconds < 0
            or not math.isfinite(arguments.temperature) or not 0 <= arguments.temperature <= 2
            or not 1 <= arguments.port <= 65535):
        raise SystemExit("runs must be positive, temperature within 0..2, margins/wait non-negative, and port within 1..65535")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", arguments.run_tag):
        raise SystemExit("run-tag must contain only letters, digits, dot, underscore or hyphen")
    try:
        raise SystemExit(run(arguments))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Benchmark setup failed: {error}") from error
