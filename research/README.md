# DuckDB-Zarr GeoZarr SQL research

Experimental research branch. See the [quickstart](QUICKSTART.md) for installation, [limitations](LIMITATIONS.md) for supported scope, and examples for [basic selection](examples/basic-selection/README.md), [native reductions](examples/native-reductions/README.md) and [agricultural analytics](examples/agricultural-analytics/README.md). The pinned base is DuckDB-Zarr upstream `425160886bb513094e3e37b91de5a1cf9b4104ca`. The [public research branch](https://github.com/DonvanGrobler/duckdb-zarr/tree/research/geozarr-sql) contains the source and examples. Build it locally to run these experiments. The community extension has a separate distribution. The engine is **unmodified** stock DuckDB 2.0.1 (`8d78114e90a53823803660bf821f6073ac87da8c`). No GDAL read path, engine patch, private C++ ABI bridge, accepting predicates, or transparent aggregate rewrite.

## Linux AMD64 reproduction

Requirements: clean local clone containing the pinned revision; Git, Rust **1.100.1** (`rustup toolchain install 1.100.1` and select it), C compiler and system OpenSSL development headers/pkg-config, Python 3.12 with `duckdb==2.0.1`. The clean-build compiler profile is release, LTO disabled, debuginfo stripped, system OpenSSL; Cargo.lock pins all Rust dependencies (including zarrs 0.23.10 and duckdb/libduckdb-sys 1.20001.0). `cargo build --locked` fetches public crates when needed; set `P2_OFFLINE=1` only if a validated local Cargo registry cache already contains the locked dependencies. The source does not require the frozen experiment workspace or dataset files.

After following the [checkout instructions](QUICKSTART.md), run these commands from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install 'duckdb==2.0.1'
export RUSTUP_TOOLCHAIN=1.100.1
bash research/run_demo.sh /path/to/new-work-dir
```

This builds the common library with experimental C-v2 feature, stamps three **unsigned local Linux AMD64** variants and runs a deterministic independently checked example. It does not publish to community distribution, contact maintainers, or change any remote repository. The public C-v2 API is unstable and pinned to 2.0.1; the footer is not a compatibility bypass. `bash research/build.sh` builds without executing the demo. To build default V1 only, omit `--features advisory-observer` from the cargo invocation; do not load a V2 artifact from such a build.

## SQL entrypoints and opt-in

Build generates different basenames and footers from a **common source shared library**. They are separate loadable extension artifacts to preserve both registration pathways; no binaries are distributed in this package. The stable artifact preserves existing SQL including `read_zarr`, metadata/catalog and replacement scan. The public C-v2 experimental artifact registers a separate `read_zarr_experimental` function; loading it does not replace stable V1. `zarrreduce` registers two explicit native reduction functions only. Use `allow_unsigned_extensions=true` only for these local, trusted research artifacts in an isolated database. Do not mix unsigned research extensions into an untrusted production SQL session.

```sql
LOAD '/path/to/zarr.duckdb_extension';
LOAD '/path/to/zarrv2.duckdb_extension';
LOAD '/path/to/zarrreduce.duckdb_extension';
SELECT t, value FROM read_zarr('demo.zarr') WHERE y=8 AND x=4 ORDER BY t;
SELECT t, value FROM read_zarr_experimental('demo.zarr', pruning := 'cell') WHERE y=8 AND x=4 ORDER BY t;
```

The experimental reader accepts the named-only VARCHAR argument `pruning`: omitted or `'off'` disables advisory planning; `'chunk'` selects candidate chunks and `'cell'` also selects candidate cells. Values are case-sensitive; explicit NULL and invalid strings are rejected at bind. The mode is owned by this scan's bind data; no environment variable selects it. Exact DuckDB SQL filters remain in the plan. Residual filtering removes excess candidates but cannot recover omitted rows. The [maintainer guidance](https://github.com/duckdb/duckdb/discussions/27525) is encouraging, not a universal documented ownership guarantee. See [the lifecycle gate](tests/advisory/README.md).

## Explicit native Float32 reductions

The reducer does not inspect WHERE filters applied to the output of the table function. Select input pixels using explicit `bounds`, and group only by the supported input dimension.

```sql
SELECT group_key,
       coalesce(sum(selected_count),0)::BIGINT AS selected,
       coalesce(sum(valid_count),0)::BIGINT AS n,
       b5b_sum(partial_exact) AS total,
       b5b_sum(partial_exact)/nullif(sum(valid_count),0) AS mean,
       min(partial_min),max(partial_max)
FROM read_zarr_reduce_b5b('demo.zarr', bounds := [['y','0','15'],['x','0','15']], group_axis := 't')
GROUP BY group_key ORDER BY group_key;
```

For supported **integer** values, use `sum(partial_sum)` instead of `b5b_sum(partial_exact)` (the exact-state BLOB is for Float32). Count all cells with `selected_count`, non-NULL with `valid_count`. For global reduction omit the `group_axis` argument and outer GROUP BY; the count expressions return zero for empty input, sum/mean/extrema NULL. Float32 finite sums merge an exact fixed-width integer accumulator in units of 2^-149 and round once to binary64; AVG divides the rounded SUM by count, not a promise of correctly rounded rational mean, and SQL SUM/NumPy may differ legitimately due to accumulation order. Handle NaN/infinity through defined DuckDB-like semantics and keep NULL distinct. See [limitations](LIMITATIONS.md) for the numerical contract and unsupported scope.

No unsupported inputs are automatically rerouted to the reducer: one regular dense numeric variable, plain Float32 or supported bounded integer, aligned data/chunk shape and supported integer grouping axis; additional encodings, sparse/multiple/misaligned values, Float64, geometry-aware selection, and packed-value reduction are excluded. Explicit reduction has its own execution-local cursor and decode state and shares immutable reader plans, not advisory masks. B3 projected affine metadata is deferred. B4 geometry, Icechunk, GDAL, authenticated cloud for C-v2, WASM and transparent aggregate pushdown are outside the integration.

## Demonstration and smoke workloads

`generate_fixture.py` creates synthetic V2 stores with the same analytical ordinal value formula as the earlier frozen suite (`t/4 + y/2 + x/8`). It deliberately does not include frozen or third-party data. The demo uses a tiny 16×32×32 store, point at `(y=8,x=4)`, expected values `4.5+t/4`; full count 16,384, sum 189,440, mean 11.5625, min 0, max 23.125. The smoke harness accepts the larger **locally generated** layouts or prior frozen fixture root and optionally the independently validated U5 binaries (not supplied here). It times execute+fetch in fresh processes and one repeat, not cold OS cache. It retains raw results and separately collects EXPLAIN ANALYZE. It does not imply cumulative speedups or production/cloud timing.

The extended typed fixture generator and numerical gates use NumPy 2.3.5 and zarr 3.4.2 (Python 3.12.16; optional beyond the basic demo). For fresh typed tests use:

```sh
pip install numpy==2.3.5 zarr==3.4.2
python research/generate_typed_fixtures.py /path/to/typed-fixtures
python research/typed_gate.py /path/to/typed-fixtures /path/to/stock-baseline/zarr.duckdb_extension /path/to/integrated/zarr.duckdb_extension /path/to/integrated/zarrv2.duckdb_extension
```

The baseline is the pinned **unmodified** stock extension build; use its source and same locked release profile, not an arbitrary signed community artifact. The separate P2 evidence archive contains U4d and B5b full test sources and evidence; these historical files are not installation prerequisites. The research branch distributes source only. The ordinary stable ABI was preserved in the registration, but a full 1.5.6/WASM compatibility release has not been requalified for the combined branch.

## P3 agricultural analytics demonstration

The P3 follow-up adds tests and a reproducible example without changing reader source. See [advisory lifecycle regression](tests/advisory/README.md) and [mixed agricultural analytics](examples/agricultural-analytics/README.md), including the exact SQL, fixture generation, independent validation and figures. U4d stays opt-in; maintainer guidance in [DuckDB discussion #27525](https://github.com/duckdb/duckdb/discussions/27525) is not a formal universal ownership guarantee. No engine modification, predicate acceptance, automatic geometry pushdown or polygon use of the explicit reducer is introduced.
