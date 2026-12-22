# 2. Explicit multidimensional reduction

Run [the quickstart](../../QUICKSTART.md) for the same generated Float32 array. The native reducer emits partial states instead of a relational row per selected cell, and the query merges them explicitly.

```sql
SELECT sum(valid_count) AS n,
       b5b_sum(partial_exact) AS total,
       b5b_sum(partial_exact)/nullif(sum(valid_count),0) AS mean,
       min(partial_min), max(partial_max)
FROM read_zarr_reduce_b5b('demo.zarr');
```

Expected: n=16384, total=189440, mean=11.5625, min=0, max=23.125. The quickstart compares ordinary SQL aggregations. The reducer is independently loaded and uses explicit input bounds, not downstream WHERE conditions on partial states. See the [research guide](../../README.md) for a grouped input example.
