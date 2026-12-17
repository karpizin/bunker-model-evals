#!/usr/bin/env bash
# Keep the AMD entry point while allowing the caller to choose any GGUF catalog.
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec python3 "$script_dir/run_v3_1_model_catalog.py" "$@"
