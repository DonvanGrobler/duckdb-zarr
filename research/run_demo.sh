#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
work=${1:-"$repo/research-output"}
mkdir -p "$work";work=$(realpath "$work")
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$work/target}" P2_OUTPUT="$work/extensions"
cd "$repo"
"$here/build.sh"
"${PYTHON:-python3}" "$here/demo.py" "$P2_OUTPUT" "$work/demo"
