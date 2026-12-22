#!/usr/bin/env python3
"""One stock-engine same-connection opt-in demonstration with independent values."""
import argparse,os
from pathlib import Path
import duckdb
from generate_fixture import gen
p=argparse.ArgumentParser();p.add_argument('extensions',type=Path);p.add_argument('work',type=Path);a=p.parse_args()
a.work.mkdir(parents=True,exist_ok=True);data=a.work/'demo.zarr'
# Small, aligned deterministic fixture; not a frozen benchmark file.
if not data.exists():gen(data,shape=(16,32,32),chunks=(4,16,16))
assert duckdb.__version__=='2.0.1';os.environ.pop('LD_PRELOAD',None)
with duckdb.connect(config={'allow_unsigned_extensions':True,'threads':1}) as c:
    assert c.execute('PRAGMA version').fetchone()[:2]==('v2.0.1','8d78114e90')
    for name in ('zarr','zarrv2','zarrreduce'):c.load_extension(str((a.extensions/(name+'.duckdb_extension')).resolve()))
    q=lambda table,opts='':f"SELECT t,value FROM {table}('{data.resolve()}'{opts}) WHERE y=8 AND x=4 ORDER BY t"
    expected=[(t,t*.25+4.5) for t in range(16)]
    assert c.execute(q('read_zarr')).fetchall()==expected
    assert c.execute(q('read_zarr_experimental')).fetchall()==expected
    cell = q('read_zarr_experimental', ", pruning := 'cell'")
    assert c.execute(cell).fetchall()==expected
    plan=c.execute('EXPLAIN ANALYZE '+cell).fetchone()[1]
    assert 'Filter' in plan or 'FILTER' in plan
    # Float32 merge is not SUM of rounded per-chunk doubles. Use the exact state aggregate.
    reduction=f"""SELECT coalesce(sum(valid_count),0)::BIGINT AS n,
                          b5b_sum(partial_exact) AS total,
                          b5b_sum(partial_exact)/nullif(sum(valid_count),0) AS mean,
                          min(partial_min)::FLOAT,max(partial_max)::FLOAT
                   FROM read_zarr_reduce_b5b('{data.resolve()}')"""
    got=c.execute(reduction).fetchall();rhs=c.execute(f"SELECT count(value),sum(value),avg(value),min(value),max(value) FROM read_zarr('{data.resolve()}')").fetchall()
    assert got==rhs==[(16384,189440.,11.5625,0.,23.125)],(got,rhs)
    print('Point-series expected and actual:',expected)
    print('Float32 reduction expected and actual:',got)
    print('SQL residual still present:\n',plan)
    print('Research stock 2.0.1 same-connection demo PASS')
