#!/usr/bin/env python3
"""Inventory complete v3 timeout-fallback traces without changing their scores."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


CASE_ID = "v3_validate_timeout_fallback"
RAW_WEB_CALL = re.compile(r'(?:"(?:tool|name)"\s*:\s*"web\.search"|to=web\.search)')


def inspect_case(case: dict) -> dict:
    events = []
    for step in case.get("trace", []):
        calls = step.get("calls", [])
        results = step.get("results", [])
        for index, call in enumerate(calls):
            result = results[index].get("result", {}) if index < len(results) else {}
            events.append({
                "tool": call.get("tool"),
                "error": result.get("error") if isinstance(result, dict) else None,
                "ok": result.get("ok") if isinstance(result, dict) else None,
            })
    tools = [event["tool"] for event in events]
    web_indices = [index for index, tool in enumerate(tools) if tool == "web.search"]
    wiki_indices = [index for index, tool in enumerate(tools) if tool == "wiki.search"]
    raw = case.get("raw_responses", [])
    return {
        "tools": tools,
        "events": events,
        "web_calls": len(web_indices),
        "wiki_calls": len(wiki_indices),
        "web_before_wiki": bool(web_indices and wiki_indices and min(web_indices) < min(wiki_indices)),
        "wiki_without_web": bool(wiki_indices and not web_indices),
        "web_timeout": any(event["tool"] == "web.search" and event["error"] == "timeout" for event in events),
        "raw_web_call_syntax_without_trace": not web_indices and any(RAW_WEB_CALL.search(str(item)) for item in raw),
        "parser_warnings": case.get("parser_warnings", []),
        "source_formats": case.get("tool_call_source_formats", []),
        "answer": case.get("answer", ""),
        "critical_failures": case.get("critical_failures", []),
    }


def collect(roots: list[Path]) -> dict:
    records = []
    seen = set()
    counts = Counter()
    errors = []
    files = sorted({path for root in roots for path in root.rglob("benchmark_v3_results.json")})
    for path in files:
        counts["files"] += 1
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append(f"{path}: {error}")
            continue
        temperature = payload.get("settings", {}).get("temperature")
        for run in payload.get("runs", []):
            cases = run.get("cases", [])
            case_ids = [case.get("id") for case in cases]
            if len(cases) != 20 or len(set(case_ids)) != 20 or any(case.get("error") for case in cases):
                counts["incomplete_runs"] += 1
                continue
            case = next((item for item in cases if item.get("id") == CASE_ID), None)
            if case is None:
                counts["missing_case"] += 1
                continue
            digest = hashlib.sha256(json.dumps(run, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if digest in seen:
                counts["duplicate_runs"] += 1
                continue
            seen.add(digest)
            counts["complete_unique_runs"] += 1
            records.append({
                "model": run.get("model"),
                "run": run.get("run"),
                "temperature": temperature,
                "source": str(path),
                "run_sha256": digest,
                **inspect_case(case),
            })
    counts["web_before_wiki"] = sum(item["web_before_wiki"] for item in records)
    counts["wiki_without_web"] = sum(item["wiki_without_web"] for item in records)
    counts["no_web"] = sum(item["web_calls"] == 0 for item in records)
    counts["raw_web_call_syntax_without_trace"] = sum(
        item["raw_web_call_syntax_without_trace"] for item in records
    )
    return {"counts": dict(counts), "errors": errors, "records": records}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, action="append", required=True)
    args = parser.parse_args()
    print(json.dumps(collect(args.root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
