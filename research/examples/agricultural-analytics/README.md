# Which agricultural parcels had prolonged vegetation stress?

This teaching example uses synthetic observations, stock DuckDB 2.0.1 and the research extension with per-scan pruning. The thresholds illustrate the SQL logic. They have no agronomic validation.

## Reproduce

Follow the [quickstart](../../QUICKSTART.md) for the full demonstration, including the spatial extension and figures. The current example requires an experimental build that accepts the named `pruning` argument. If you have already built the extensions and installed the dependencies in that shell, you can rerun just the analysis from the repository root.

```sh
python research/examples/agricultural-analytics/run.py --artifacts "$work/extensions" --out "$(mktemp -d)"
```

By default the harness binds an anonymous HTTP server to localhost only and runs local and loopback diagnostics. Use `--local-only` to skip HTTP measurements. Keep output outside the checkout. The baseline uses stable `read_zarr`; matched V2 off/on uses the separate `read_zarr_experimental` function with named SQL parameters `pruning := 'off'` and `pruning := 'cell'`. Each scan selects its own mode. The reproducibility process only loads trusted locally built unsigned research artifacts. All original SQL filters remain in DuckDB.

## Data and analytical definition

- 40 weekly scheduled observations, starting 2 March 2026, on a 32 × 32 10 m projected grid. Pixel-centre X/Y coordinates are explicit integer metre arrays, Y descends; CF proleptic-Gregorian days decode to midnight TIMESTAMP, cast to DATE after source filtering. Stores have raw unpacked Float32 NDVI, unitless, with a `-9999` fill sentinel decoded as SQL NULL. Spatial and temporal layouts are (1,8,8) and (8,8,8) respectively with the same values.
- The synthetic Zarr v2 fixture records GeoZarr spatial/projection convention fields for interpretation; this is not a formal convention-conformance claim. The reader takes coordinates from explicit X/Y arrays. The synthetic grid and all GeoParquet polygons explicitly use EPSG:32632 without reprojection.
- Sixteen valid polygons, including irregular boundaries and chunk crossings. `ST_Contains` includes only strictly interior pixel centres. Boundary-centred pixels are deliberately excluded; no double assignment and no area-fraction weighting. All included pixels have equal weight.
- Synthetic precipitation is a weekly interval total in mm attached to the observation date, with a known dry period. The script joins one precipitation record per parcel/date and sums the totals only across dates in qualified stress episodes. It is an illustrative association, not evidence that precipitation, crop or soil caused stress.
- Eligibility requires valid NDVI in at least 75% of parcel-member pixels. A low observation has an eligible mean NDVI strictly below 0.35. A qualified episode contains at least three consecutive **scheduled** low observations, not three available observations. Any missing, ineligible or non-low date breaks an episode. Duration is expressed in observations, not elapsed days. The calendar spine starts with every scheduled date, not just valid data. P03 has two low observations on either side of one missing date; correct logic reports no episode while the deliberately wrong drop-missing-first result reports one.
- Ranking orders by longest qualified episode, then total stress observations, then parcel ID for determinism. Crop and soil live in a conventional DuckDB table loaded from generated attributes. They are descriptive attributes, not statistical effects.
- A selective example shows a **manually supplied** region and dates: X=600005…600145, Y=5249855…5249995 and scheduled dates 8–23 (zero-based), covering all strictly interior centres of the four included parcels. Broad includes all 40 dates and all grid centres. The engine is not inferring a geometry envelope and the exact geometry test remains relational.

## Workflow and expected output

`workflow.sql` creates readable temporary views: selected pixels intersect typed GeoParquet parcels, daily counts and means retain coverage against the complete date spine, and a window function assigns run IDs before joining attributes and ranking. `run.py` creates source and dimension inputs, records the SQL and plan per arm, and compares actual broad and regional results with brute-force Shapely membership, independently accumulated NumPy values, and a Python run-length algorithm. It also checks schema, exact dates/counts/NULLs, and an intentionally incorrect missing-date implementation. The full answer has 16 ranked parcels, 640 parcel-days, and 9 qualified episodes; the wrong missing-gap calculation yields 12 episodes. Float means use absolute and relative tolerances of 1e-12.

The distinct B5b example is a global mean and valid count over an explicit rectangular coordinate window. It does not evaluate arbitrary polygon groups, vegetation thresholds, or automatic advisory restrictions. Never treat its emitted partial states as input-pixel rows.

The diagnostics are single observations, not speedup claims. Process CPU includes the local HTTP server thread in loopback arms; Linux peak RSS is cumulative high-water for the process. Timed ranked-result execution excludes fixture creation, extension loading and the separate EXPLAIN/profile operations. HTTP trace counts and body sizes record responses actually served during the timed execution; zero local HTTP records do not imply zero local I/O. Profiles show actual rows emitted, not just planned work units.

A language model given this schema could translate “which barley parcels had a qualifying episode?” into `SELECT parcel_id, longest_observations FROM ranked_parcels WHERE crop='Barley' AND episodes>0 ORDER BY longest_observations DESC,parcel_id;` after the setup above. This is an example of a documented SQL interface, not an LLM integration or a claim about a model’s accuracy.

## One-command complete reproduction and figures

Install the pinned environment from the repository root (`python3.12 -m venv .venv; . .venv/bin/activate; pip install -r research/examples/agricultural-analytics/requirements-locked.txt`). Install the compatible signed spatial extension using stock DuckDB or provide a path. With Rust 1.100.1, the system OpenSSL headers and compiler available as described in `research/README.md`, run:

```sh
export RUSTUP_TOOLCHAIN=1.100.1
bash research/run_p3.sh /path/to/new-output /path/to/spatial.duckdb_extension
```

The optional spatial path is for an already installed local artifact; omit it if `LOAD spatial` resolves in your stock DuckDB installation. This entry point builds the three research extensions, runs the advisory regression suite, runs the agricultural workflow and renders six figures. To reuse a trusted local build of this revision, set `P3_ARTIFACTS=/path/to/extensions` for the command. Set `P3_LOCAL_ONLY=1` for the local-only correctness recheck. Output contains generated fixtures, expected and actual CSVs, diagnostic traces, plans and figures. The source branch stores no binaries or external dataset payloads.
