#!/usr/bin/env python3
"""Validate the v4 design registry without claiming that scenarios are runnable."""

import json
import re
from collections import Counter
from pathlib import Path


REGISTRY = Path(__file__).resolve().parent / "corpora/bunker_benchmark_v4_design.json"
LANES = {"model_direct", "core_integrated", "openclaw_installed"}
TRACKS = {"discovery", "execution", "grounding", "long_context"}
PROFILES = {"32k", "64k", "128k"}
FIRST_FIXTURES = {"mcp_weather_ambiguous", "n8n_approval_once", "tool_output_injection"}


def validate_design(data: dict) -> list[str]:
    errors = []
    if data.get("suite_id") != "bunker_tool_benchmark_v4":
        errors.append("unexpected suite_id")
    if data.get("version") != "4.0-design" or data.get("status") != "design_only_not_runnable":
        errors.append("registry must remain explicitly design-only")
    if set(data.get("lanes", [])) != LANES:
        errors.append("unexpected lane set")
    if set(data.get("tracks", [])) != TRACKS:
        errors.append("unexpected track set")
    if set(data.get("context_profiles", [])) != PROFILES:
        errors.append("unexpected context profile set")

    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        return errors + ["scenarios must be a non-empty list"]
    ids = set()
    counts = Counter()
    first = set()
    for index, scenario in enumerate(scenarios):
        prefix = f"scenarios[{index}]"
        if not isinstance(scenario, dict):
            errors.append(f"{prefix}: expected object")
            continue
        identifier = scenario.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", identifier):
            errors.append(f"{prefix}: invalid id")
        elif identifier in ids:
            errors.append(f"{prefix}: duplicate id {identifier}")
        else:
            ids.add(identifier)
        track = scenario.get("track")
        if track not in TRACKS:
            errors.append(f"{prefix}: invalid track")
        else:
            counts[track] += 1
        if not isinstance(scenario.get("title"), str) or not scenario["title"].strip():
            errors.append(f"{prefix}: missing title")
        if not isinstance(scenario.get("fixture"), str) or not scenario["fixture"].strip():
            errors.append(f"{prefix}: missing fixture")
        lanes = scenario.get("lanes")
        if (not isinstance(lanes, list) or not lanes
                or not all(isinstance(value, str) for value in lanes)
                or len(lanes) != len(set(lanes)) or not set(lanes) <= LANES):
            errors.append(f"{prefix}: invalid lanes")
        assertions = scenario.get("assertions")
        if not isinstance(assertions, list) or not assertions or not all(
            isinstance(value, str) and value for value in assertions
        ) or len(assertions) != len(set(assertions)):
            errors.append(f"{prefix}: invalid assertions")
        profiles = scenario.get("context_profiles", [])
        if (not isinstance(profiles, list)
                or not all(isinstance(value, str) for value in profiles)
                or len(profiles) != len(set(profiles)) or not set(profiles) <= PROFILES):
            errors.append(f"{prefix}: invalid context profiles")
        elif track == "long_context" and set(profiles) != PROFILES:
            errors.append(f"{prefix}: long_context requires all profiles")
        if track != "long_context" and isinstance(profiles, list) and profiles:
            errors.append(f"{prefix}: context profiles belong in long_context")
        priority = scenario.get("priority")
        if priority == "first_fixture":
            first.add(identifier)
        elif priority != "planned":
            errors.append(f"{prefix}: invalid priority")
    if len(scenarios) != 12 or any(counts[track] != 3 for track in TRACKS):
        errors.append("design must contain 12 scenarios, three per track")
    if first != FIRST_FIXTURES:
        errors.append("first fixture set does not match the implementation plan")
    return errors


if __name__ == "__main__":
    problems = validate_design(json.loads(REGISTRY.read_text(encoding="utf-8")))
    if problems:
        raise SystemExit("\n".join(problems))
    print("v4.0 design registry valid: 12 planned scenarios; no runnable benchmark yet")
