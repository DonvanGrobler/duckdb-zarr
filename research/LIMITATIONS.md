# Research limitations

- Linux x86-64 and unmodified DuckDB 2.0.1 are the demonstration target. The public C v2 interface used here is unstable. Upstream community distributions, other engine versions, and research WASM support are not qualified by this example.
- Ordinary `read_zarr` remains distinct from `read_zarr_experimental`. Modes are per table-function invocation, immutable at bind, off by default. Supported coordinate predicates can be used to retain candidate chunks and optionally cells. Unsupported/uncertain predicates fall back conservatively. All exact SQL predicates remain relational. No geometry predicate pushdown, affine-coordinate interpretation, accepted filters or private ABI.
- Every execution using a stored advisory restriction must retain every row that could satisfy its effective query restrictions. Retained filters cannot restore missing rows. [Maintainer guidance](https://github.com/duckdb/duckdb/discussions/27525) is encouraging but not a universal formal guarantee; keep the feature opt-in.
- A session-scoped default is feasible in principle using public C v2 custom option registration and context settings access. It would need explicit precedence, copies at bind, and validated prepared-plan behavior when the setting changes. No such setting is exposed here.
- The explicit native reducer supports selected dense aligned integer/Float32 inputs, not Float64, arbitrary predicates or polygon groups. Finite Float32 sums use a fixed-width exact accumulator and round once to binary64. AVG divides that rounded sum by valid count, not a correctly-rounded exact rational mean guarantee. Use the exact-state merge for Float32 and retain separate valid and selected counts.
- The C v2 scanner's local and controlled loopback HTTP experiment does not qualify every backend, permission model or dataset representation. No GDAL raster read path or new storage backend is introduced.
- The agricultural workflow uses synthetic weekly NDVI, projected pixel centres and strict interior polygon membership. Its thresholds are not agronomic recommendations; associations are not causal. Local/loopback diagnostics are not production-cloud measurements.

## Implementation readiness

| Capability | Classification | Reason and next action |
|---|---|---|
| U1a execution-state isolation | Independent upstream consideration | Narrow ownership refactoring, prepare independently; existing PR #84 remains outside P2. Do not frame as demonstrated original bug or scan throughput improvement. |
| B1a flat-index dense emission | Independent upstream consideration | Separate reviewed optimisation with fallback and detailed invariant message. Existing PR #85 stays independent; no P2 push. |
| B1b coordinate emission | Independent upstream consideration | Small shared-sink port; typed gates support narrow fast path. Review separately after B1a and perform supported platform qualification before public merge. |
| C-v2 native scan registration | Experimental research distribution | Public-facing but unstable ABI, local and controlled loopback HTTP only; V1 remains unchanged. Requires platform, backend/context and SDK compatibility discussion for upstream. |
| U4d advisory chunk and cell selection | Requires maintainer clarification | Actual stock-engine tested-case parity, not a general guarantee. Keep disabled by default; only in isolated explicitly opted-in queries. Need documented all-consumer entailment/ownership or supported scan-local state mechanism before upstream/production enablement. |
| B5b explicit native reducer | Experimental research distribution | Modular, stable C ABI registration and independent of private bridge/optimizer. Validated finite Float32 exact-state merge and guarded integer path; remaining dtype/encoding/overflow/interface/WASM limitations and long-term review need further gates. Do not label transparent pushdown. |
| B3 affine projected coordinates | Excluded from primary branch; further correctness investigation | Separately assessed parser/projection; planner needs declared-column-aware provider identity, no blind B2 patch transplant. |
| B4, U4c exact acceptance, private B2 bridge, modified-engine U2c, filesystem experimental integration, geometry-aware pruning | Excluded | Not required for the stock integrated research target. U4c actual wrong-result witnesses remain valid; no old evidence changed. |

The legacy reducer-only `B5A_DIAG` instrumentation remains opt-in for local developers (unit counts and elapsed nanoseconds only); it is not enabled by these examples. The advisory runtime no longer prints pointer identities or plan/init diagnostics. Use EXPLAIN ANALYZE and the HTTP harness for observable scan and request evidence.
