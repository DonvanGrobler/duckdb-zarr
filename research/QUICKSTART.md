# Quickstart: GeoZarr SQL research branch

This source-only recipe targets Linux x86-64, Python 3.12, Rust 1.100.1, and stock DuckDB 2.0.1. Install Git, a C/C++ toolchain, pkg-config, and system OpenSSL development headers (for Ubuntu: `sudo apt-get install build-essential pkg-config libssl-dev python3.12-venv`). Have Rustup available. Build in an isolated checkout of this branch.

```sh
rustup toolchain install 1.100.1
export RUSTUP_TOOLCHAIN=1.100.1
python3.12 -m venv .venv-research
. .venv-research/bin/activate
python -m pip install 'duckdb==2.0.1'
bash research/run_demo.sh "$(mktemp -d)"
```

The last command builds and runs two validated examples: a 16-row [point series](examples/basic-selection/README.md) and an explicit [Float32 reduction](examples/native-reductions/README.md). Cargo downloads the public locked dependencies when needed; no private packages are required. The build makes local unsigned `zarr`, `zarrv2` and `zarrreduce` artifacts. Only enable unsigned loading in a trusted, isolated research database. Do not copy these artifacts over a community install. The C v2 artifact is version-pinned; if loading reports an ABI mismatch check `python -c 'import duckdb; print(duckdb.__version__)'` and rebuild in a fresh output directory.

## Complete agricultural demonstration

With that environment active, install the demonstration dependencies and stock spatial extension once. No external datasets, Xarray or Dask are needed.

```sh
python -m pip install -r research/examples/agricultural-analytics/requirements-locked.txt
python -c "import duckdb; duckdb.connect().execute('INSTALL spatial')"
bash research/run_p3.sh "$(mktemp -d)"
```

The last command builds the research artifacts, runs the advisory regression suite, generates the inputs, validates the SQL, including named-mode tests, and renders six figures. If the stock extension has already been installed elsewhere, pass its absolute path as a second positional argument to `run_p3.sh`. With a restricted network, pre-stage that signed stock artifact and a matching Cargo registry cache; use `P2_OFFLINE=1` for the Cargo build only if all locked dependencies are cached. Set `P3_LOCAL_ONLY=1` to skip HTTP measurements. The expected outcome is 16 parcels, 40 dates, eight qualifying parcels, nine episodes; missing observations break runs. See the [scientific and SQL walkthrough](examples/agricultural-analytics/README.md).
