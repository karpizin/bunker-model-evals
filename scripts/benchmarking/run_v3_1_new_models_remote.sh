#!/usr/bin/env bash
# Sequential v3.1 evaluation of the four December 2026 GGUF arrivals on AMD.
set -euo pipefail
umask 077

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
eval_root=$(cd -- "$script_dir/../.." && pwd)
runner="$script_dir/bunker_benchmark_v3.py"
rescorer="$script_dir/rescore_bunker_benchmark_v3.py"
suite="$script_dir/corpora/bunker_benchmark_v3.json"
rubric="$script_dir/corpora/bunker_benchmark_v3_1_semantic_rubric.json"
server_helper=${SERVER_HELPER:-$HOME/bunker-data/benchmarks/bunker-v3-1-dec17-fresh-models/model-server.sh}
output_root=${OUTPUT_ROOT:-$HOME/bunker-data/benchmarks/bunker-v3-1-dec17-fresh-models/v3-1-results}
run_tag=${RUN_TAG:-20261217-new-models}
runs=${RUNS:-1}
q2_wait_seconds=${Q2_WAIT_SECONDS:-7200}
api=http://127.0.0.1:18131
models=(qwen-q4 inkling-iq4 inkling-q8 qwen-q2)

usage() {
  printf 'Usage: [RUNS=1] [Q2_WAIT_SECONDS=7200] %s [--list|--check]\n' "${0##*/}" >&2
}

if [[ ${1:-} == --list && $# -eq 1 ]]; then
  printf '%s\n' "${models[@]}"
  exit 0
fi
if [[ $# -gt 1 || ( $# -eq 1 && ${1:-} != --check ) ||
      ! $runs =~ ^[1-9][0-9]*$ || ! $q2_wait_seconds =~ ^(0|[1-9][0-9]*)$ ||
      ! $run_tag =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
  usage
  exit 2
fi

for path in "$runner" "$rescorer" "$suite" "$rubric"; do
  [[ -f $path ]] || { printf 'Missing benchmark file: %s\n' "$path" >&2; exit 2; }
done
[[ -x $server_helper ]] || { printf 'Missing model-server.sh: %s\n' "$server_helper" >&2; exit 2; }
command -v python3 >/dev/null
command -v jq >/dev/null
command -v curl >/dev/null
command -v flock >/dev/null
command -v ss >/dev/null
python3 "$runner" --suite "$suite" --validate-only
python3 - "$suite" "$rubric" <<'PY'
import json
import sys
suite = json.load(open(sys.argv[1], encoding="utf-8"))
rubric = json.load(open(sys.argv[2], encoding="utf-8"))
assert len(suite["cases"]) == 20, "Expected the original 20-case suite"
assert rubric["base_suite_id"] == suite["suite_id"], "v3.1 rubric/suite mismatch"
PY

if [[ ${1:-} == --check ]]; then
  printf 'Benchmark files and local dependencies are ready at %s\n' "$eval_root"
  exit 0
fi

mkdir -p "$output_root/logs"
exec 8>"$output_root/queue.lock"
flock -n 8 || { printf 'Benchmark queue is already running\n' >&2; exit 3; }
status_file="$output_root/status.tsv"
if [[ ! -e $status_file ]]; then
  printf 'timestamp\tmodel\tstatus\tdetail\n' >"$status_file"
fi
record() {
  printf '%s\t%s\t%s\t%s\n' "$(date -u '+%FT%TZ')" "$1" "$2" "$3" | tee -a "$status_file"
}

server_pid=
cleanup_server() {
  if [[ -n $server_pid ]]; then
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" 2>/dev/null || true
    server_pid=
  fi
}
trap cleanup_server EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

model_alias() {
  case "$1" in
    qwen-q4) printf Qwen4-35B-A3B-Q4_K_M ;;
    qwen-q2) printf Qwen4-35B-A3B-UD-Q2_K_XL ;;
    inkling-iq4) printf Inkling-2-Mini-IQ4_NL ;;
    inkling-q8) printf Inkling-2-Mini-Q8_0 ;;
  esac
}

result_complete() {
  python3 - "$1" "$2" "$runs" "$suite" <<'PY'
import json
import sys
from pathlib import Path
path, model, expected_runs, suite_path = sys.argv[1:]
if not Path(path).is_file():
    raise SystemExit(1)
payload = json.loads(Path(path).read_text(encoding="utf-8"))
wanted = {item["id"] for item in json.loads(Path(suite_path).read_text(encoding="utf-8"))["cases"]}
runs = {int(item["run"]): item for item in payload.get("runs", []) if item.get("model") == model}
for index in range(1, int(expected_runs) + 1):
    cases = runs.get(index, {}).get("cases", [])
    if len(cases) != len(wanted) or {item.get("id") for item in cases} != wanted or any(item.get("error") for item in cases):
        raise SystemExit(1)
PY
}

q2_ready() {
  local directory="$HOME/bunker-data/models/qwen4-35b-a3b-unsloth-ud-q2-k-xl-85a51187"
  local first="$directory/Qwen4-35B-A3B-UD-Q2_K_XL-00001-of-00002.gguf"
  local second="$directory/Qwen4-35B-A3B-UD-Q2_K_XL-00002-of-00002.gguf"
  [[ -f $first && -f $second && ! -L $first && ! -L $second &&
           ! -e $first.part && ! -e $second.part &&
           $(stat -c '%s' "$first") == 16161538144 &&
           $(stat -c '%s' "$second") == 11520258240 ]]
}

wait_for_q2() {
  local deadline=$((SECONDS + q2_wait_seconds))
  until q2_ready; do
    if (( SECONDS >= deadline )); then return 1; fi
    sleep 15
  done
}

failed=0
for model in "${models[@]}"; do
  alias=$(model_alias "$model")
  run_id="v3-1-${model}-${run_tag}"
  result_dir="$output_root/$run_id"
  result_path="$result_dir/benchmark_v3_results.json"
  semantic_json="$result_dir/benchmark_v3_1_results.json"
  semantic_md="$result_dir/benchmark_v3_1_report.md"
  if [[ $model == qwen-q2 ]] && ! q2_ready; then
    record "$model" waiting "model transfer; timeout ${q2_wait_seconds}s"
    if ! wait_for_q2; then
      record "$model" pending 'model not ready on AMD'
      failed=1
      continue
    fi
  fi
  if ! "$server_helper" preflight "$model" >"$output_root/logs/$model.preflight.log" 2>&1; then
    record "$model" preflight_failed "$output_root/logs/$model.preflight.log"
    failed=1
    continue
  fi

  if ! result_complete "$result_path" "$alias"; then
    if [[ -n $(ss -H -ltn 'sport = :18131') ]]; then
      record "$model" port_busy '18131 already in use; no service stopped'
      failed=1
      continue
    fi
    server_log="$output_root/logs/$model.server.log"
    "$server_helper" serve "$model" >"$server_log" 2>&1 &
    server_pid=$!
    record "$model" loading "$server_log"
    ready=0
    deadline=$((SECONDS + 1200))
    while (( SECONDS < deadline )); do
      if ! kill -0 "$server_pid" 2>/dev/null; then break; fi
      if curl --noproxy '*' -fsS --max-time 2 "$api/health" >/dev/null 2>&1 &&
         curl --noproxy '*' -fsS --max-time 5 "$api/v1/models" |
           jq -e --arg model "$alias" 'any(.data[]; .id == $model)' >/dev/null 2>&1; then
        ready=1
        break
      fi
      sleep 2
    done
    if (( ready != 1 )); then
      record "$model" load_failed "$server_log"
      cleanup_server
      failed=1
      continue
    fi

    record "$model" benchmarking "$run_id"
    if ! python3 "$runner" --suite "$suite" --api-url "$api/v1/chat/completions" \
      --model "$alias" --runs "$runs" --temperature 0.05 --max-tokens 8192 \
      --case-timeout 600 --output-dir "$output_root" --run-id "$run_id" --resume \
      >"$output_root/logs/$model.benchmark.log" 2>&1; then
      record "$model" runner_failed "$output_root/logs/$model.benchmark.log"
      cleanup_server
      failed=1
      continue
    fi
    cleanup_server
  else
    record "$model" resume '20-case result already complete'
  fi

  if ! result_complete "$result_path" "$alias"; then
    record "$model" incomplete "$result_path"
    failed=1
    continue
  fi
  if python3 "$rescorer" --suite "$suite" --rubric "$rubric" \
    --input "$result_path" --output-json "$semantic_json" --output-report "$semantic_md" \
    >"$output_root/logs/$model.rescore.log" 2>&1; then
    record "$model" complete "$semantic_json"
  else
    record "$model" rescore_failed "$output_root/logs/$model.rescore.log"
    failed=1
  fi
done

if compgen -G "$output_root/v3-1-*/benchmark_v3_results.json" >/dev/null; then
  if python3 "$rescorer" --suite "$suite" --rubric "$rubric" \
    --input "$output_root" \
    --output-json "$output_root/combined_v3_1_results.json" \
    --output-report "$output_root/combined_v3_1_report.md" \
    >"$output_root/logs/combined.rescore.log" 2>&1; then
    record queue ranking "$output_root/combined_v3_1_report.md"
  else
    record queue ranking_failed "$output_root/logs/combined.rescore.log"
    failed=1
  fi
fi
record queue finished "exit=$failed; status=$status_file"
exit "$failed"
