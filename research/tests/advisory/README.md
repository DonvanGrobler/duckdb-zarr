# Advisory pruning: stock-engine regression gate

**Invariant:** Every execution using a stored advisory restriction must retain every row that could satisfy its effective query restrictions.

```sh
python research/tests/advisory/lifecycle.py /path/to/zarrv2.duckdb_extension > advisory-regression.jsonl
```

Use the P2 build and Python prerequisites documented in `research/README.md`. This suite generates an isolated eight-cell fixture (duplicate and irregular coordinates, valid zero and NULLs) and compares each complete ordered result with explicit independent expected rows. It checks schemas across modes, additionally verifies the projected-away predicate has a relational residual, and retains exact SQL and plans in JSONL. Generate a compact CSV using `python research/tests/advisory/summarize.py advisory-regression.jsonl > advisory-summary.csv`. It runs with the optimizer defaults, common-subplan optimization disabled, and serializer verification enabled. The disjoint aggregate UNION and serializer COUNT are the two U4c failure shapes; we test U4d with full residuals, not the unsafe exact-acceptance variant. The repeated-offer query exercises an optimizer shape from U4d; this uninstrumented suite makes no claim about the number of callback invocations or whether a particular payload was shared. Literal prepared repetition tests observable reuse semantics, not an instrumented proof that no rebind occurred.

[Maxxen’s guidance in DuckDB discussion #27525](https://github.com/duckdb/duckdb/discussions/27525#:~:text=not%20invalidating%20it) supports preserving the validity of restrictions stored in bind data through optimization. It is encouraging, not a universal documented copy/rewrite/lifecycle guarantee. Tests can catch violations, not prove their absence. SQL residual filtering rejects extra candidates; it cannot recover incorrectly omitted rows. The new API proposal remains on hold.

## Named mode and future session default

Use `read_zarr_experimental(path, pruning := 'cell')`; omitted or `'off'` disables the observer, `'chunk'` restricts work units, and `'cell'` additionally restricts candidate rows. Only the exact lowercase non-NULL strings are accepted. Each scan binds an immutable mode and never accepts predicates; original SQL filters stay in DuckDB. These tests deliberately set the obsolete environment variable to a conflicting value to verify independence. The named-mode gate additionally checks invalid/NULL values, mixed modes, actual loopback retrieval and scan output.

A future session-scoped default is feasible in principle: the pinned C v2 bindings expose custom option registration and supported/default scope; the reader already uses callback context to read options. Copy the resolved scalar at bind, define prepared-query rebind semantics and do not retain callback handles. This has not been implemented or qualified. The per-invocation mode does not remove the need for the all-consumer advisory validity invariant.
