#!/usr/bin/env bash
# Run inside the exact upstream clone after applying the supplied patches.
set -euo pipefail
repo=$(git rev-parse --show-toplevel)
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$repo"
: "${CARGO_TARGET_DIR:=$repo/target/research-p2}"
: "${P2_OUTPUT:=$repo/research-output}"
export CARGO_TARGET_DIR P2_OUTPUT
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-2} CARGO_INCREMENTAL=0
export CARGO_PROFILE_RELEASE_DEBUG=0 CARGO_PROFILE_RELEASE_STRIP=debuginfo CARGO_PROFILE_RELEASE_LTO=false OPENSSL_NO_VENDOR=1
export DUCKDB_EXTENSION_NAME=zarr DUCKDB_EXTENSION_MIN_DUCKDB_VERSION=v2.0.1
# The locked Cargo graph targets DuckDB 2.0.1 public C v2 and stable V1.
rustc --version | grep -q '^rustc 1\.100\.1 '
{ git rev-parse HEAD; rustc -Vv; cargo -V; uname -sm; pkg-config --modversion openssl; sha256sum Cargo.toml Cargo.lock; } >&2
cargo build --locked --release --features advisory-observer --lib ${P2_OFFLINE:+--offline}
python3 "$script_dir/stamp.py" "$CARGO_TARGET_DIR/release/libzarr.so" "$P2_OUTPUT"
(cd "$P2_OUTPUT" && sha256sum *.duckdb_extension)
