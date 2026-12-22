# 1. Basic coordinate selection

Run [the quickstart](../../QUICKSTART.md). The single entry point generates a 16 × 32 × 32 Zarr array with `value = t/4 + y/2 + x/8`. It loads stable and experimental binaries into stock DuckDB. Selecting x=4 and y=8 asks for a time series rather than the full array.

```sql
SELECT t, value FROM read_zarr('demo.zarr')
WHERE x=4 AND y=8 ORDER BY t;

SELECT t, value FROM read_zarr_experimental('demo.zarr', pruning := 'cell')
WHERE x=4 AND y=8 ORDER BY t;
```

Both return t=0…15 and value=4.5+t/4. The example verifies SQL residual retention; pruning is not enabled for ordinary reads or by omitting the parameter.
