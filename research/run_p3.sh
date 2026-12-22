#!/usr/bin/env bash
# From restored P2 + P3 source. Inputs: fresh output dir, optional existing local signed spatial artifact.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
work=${1:?usage: research/run_p3.sh NEW_OUTPUT_DIR [SPATIAL_EXTENSION_PATH]}
mkdir -p "$work"; work=$(realpath "$work")
if [[ -e "$work/results" || -e "$work/advisory.jsonl" ]]; then echo 'Choose an empty output directory' >&2; exit 1; fi
py=${PYTHON:-python3}
export MPLCONFIGDIR="$work/mpl-cache" PYTHONHASHSEED=0
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$work/target}" P2_OUTPUT="${P3_ARTIFACTS:-$work/extensions}"
if [[ -z ${P3_ARTIFACTS:-} ]]; then "$here/build.sh"; fi
for ext in zarr zarrv2 zarrreduce; do test -f "$P2_OUTPUT/$ext.duckdb_extension"; done
"$py" "$here/tests/advisory/lifecycle.py" "$P2_OUTPUT/zarrv2.duckdb_extension" > "$work/advisory.jsonl" 2> "$work/advisory.stderr"
"$py" "$here/tests/advisory/summarize.py" "$work/advisory.jsonl" > "$work/advisory-summary.txt"
"$py" "$here/tests/advisory/pruning_modes.py" "$P2_OUTPUT/zarrv2.duckdb_extension" > "$work/pruning-modes.jsonl"
spatial_args=()
if [[ ${P3_LOCAL_ONLY:-0} == 1 ]]; then spatial_args+=(--local-only); fi
if [[ $# -ge 2 ]]; then spatial_args+=(--spatial "$(realpath "$2")"); fi
example="$here/examples/agricultural-analytics"
"$py" "$example/run.py" --artifacts "$P2_OUTPUT" --out "$work/results" "${spatial_args[@]}" 2> "$work/demo.stderr" | tee "$work/demo.log"
"$py" "$example/visualize.py" "$work/results" "$work/figures"
