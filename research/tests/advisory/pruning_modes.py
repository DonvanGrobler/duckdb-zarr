"""SQL-local modes, exact results and observed HTTP retrieval on stock 2.0.1."""
import functools
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import numpy as np
import zarr
from lifecycle import check, connection, fixture, SETTINGS
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import trace_server as trace

MODES = (None, 'off', 'chunk', 'cell')
def scan(path, mode=None, bounds=None):
    p = str(path).replace("'", "''")
    opts = '' if mode is None else ', pruning := ' + mode
    if bounds is not None: opts += ', bounds := ' + bounds
    return f"read_zarr_experimental('{p}'{opts})"
def query_nodes(node):
    if isinstance(node,list):
        for item in node: yield from query_nodes(item)
        return
    yield node
    for child in node.get('children', []): yield from query_nodes(child)
def main(ext, work):
    local = work / 'irregular.zarr'
    fixture(local)
    desc = work / 'descending.zarr'
    g = zarr.open_group(desc, mode='w-', zarr_format=3)
    for key, vals in [('x',[9,7,7,5]), ('value',[30,0,40,50])]:
        g.create_array(key, data=np.array(vals, dtype='int32'), chunks=(2,),
                       dimension_names=('x',), compressors=None)
    zarr.consolidate_metadata(g.store)
    server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(trace.Handler, directory=str(work)))
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    url = f'http://127.0.0.1:{server.server_port}/{local.name}'
    os.environ['U4D_DIAGNOSTIC'] = 'cell'  # Deliberately conflict with default/off/chunk.
    try:
        for name, cfg in SETTINGS.items():
            with connection(ext, cfg) as c:
                for invalid in ("'bogus'", "'CELL'", "' cell'", 'NULL::VARCHAR', 'NULL'):
                    sql = f'SELECT * FROM {scan(local, invalid)}'
                    try: c.execute(sql)
                    except Exception as e:
                        assert 'pruning' in str(e).lower(), str(e)
                        print(json.dumps(dict(case='invalid', optimizer=name, argument=invalid, error=str(e).replace(str(work),'$FIXTURES'))))
                    else: raise AssertionError((name, invalid, 'expected bind error'))
                f0, f1, f2 = (scan(local, repr(m)) for m in MODES[1:])
                mixed = {
                    'identical_mixed': (f'SELECT 0 AS arm,sum(value) FROM {f0} WHERE x=7 UNION ALL SELECT 1,sum(value) FROM {f2} WHERE x=7 ORDER BY 1', [(0,40),(1,40)],('INTEGER','HUGEINT')),
                    'disjoint_mixed': (f'SELECT 0 AS arm,sum(value) FROM {f1} WHERE x=7 UNION ALL SELECT 1,sum(value) FROM {f2} WHERE x=15 ORDER BY 1', [(0,40),(1,None)],('INTEGER','HUGEINT')),
                    'selfjoin_mixed': (f'SELECT a.value,b.value FROM {f1} a CROSS JOIN {f0} b WHERE a.x=7 AND b.x=15 ORDER BY 1', [(0,None),(40,None)],('USMALLINT','USMALLINT')),
                    'bounds_intersection': (f"SELECT x,value FROM {scan(local, repr('cell'), repr([['x','7','11']]))} WHERE x<=9 ORDER BY 1,2", [(7,0),(7,40),(9,50)],('INTEGER','USMALLINT')),
                    'empty': (f'SELECT x,value FROM {f2} WHERE x=100', [],('INTEGER','USMALLINT')),
                    'fallback_or': (f'SELECT x,value FROM {f2} WHERE x=7 OR value=110 ORDER BY 1,2', [(7,0),(7,40),(12,110)],('INTEGER','USMALLINT')),
                    'descending_duplicates': (f"SELECT x,value FROM {scan(desc, repr('cell'))} WHERE x=7 ORDER BY 1,2", [(7,0),(7,40)],('INTEGER','INTEGER')),
                }
                for case,(sql,expected,schema) in mixed.items():
                    row=check(c,sql,expected,schema);row['sql']=row['sql'].replace(str(work),'$FIXTURES')
                    print(json.dumps(dict(row,case=case,optimizer=name)))
        for mode, want_chunks, want_rows in zip(MODES,(4,4,2,2),(8,8,4,2)):
            with connection(ext) as c:
                arg = None if mode is None else repr(mode)
                sql = f'SELECT value FROM {scan(url,arg)} WHERE x=7 ORDER BY value'
                trace.seen.clear(); trace.heads.clear()
                r=check(c,sql,[(0,),(40,)],('USMALLINT',))
                values=[x for x in trace.seen if '/value/c/' in x[0] and x[-1] in (200,206)]
                heads=[x for x in trace.heads if '/value/c/' in x[0]]
                assert len(values)==want_chunks,(mode,values,want_chunks)
                diag=json.loads(c.execute('EXPLAIN (ANALYZE, FORMAT JSON) '+sql).fetchone()[1])
                ops=list(query_nodes(diag['operator']))
                scans=[n for n in ops if n.get('type')=='TABLE_SCAN' and n.get('extra_info',{}).get('Function')=='READ_ZARR_EXPERIMENTAL']
                assert len(scans)==1 and scans[0]['intermediate_rows']==want_rows,(mode,scans,want_rows)
                filters=[n['extra_info'] for n in ops if n.get('type')=='FILTER']
                assert any('x = 7' in f.get('Expression','') for f in filters),(mode,filters)
                r['sql']=r['sql'].replace(str(server.server_port),'$PORT')
                print(json.dumps(dict(r,mode=mode,chunk_requests=values,chunk_heads=heads,scan_rows=want_rows,filters=filters)))
        # Explicitly demonstrate different per-scan cardinalities in one mixed statement.
        os.environ['U4D_DIAGNOSTIC'] = 'off'
        with connection(ext,"SET disabled_optimizers='common_subplan'") as c:
            f0,f1,f2=(scan(url,repr(m)) for m in MODES[1:])
            sql=f'SELECT 0 AS arm,value FROM {f0} WHERE x=7 UNION ALL SELECT 1,value FROM {f1} WHERE x=7 UNION ALL SELECT 2,value FROM {f2} WHERE x=7 ORDER BY 1,2'
            trace.seen.clear(); trace.heads.clear()
            row=check(c,sql,[(0,0),(0,40),(1,0),(1,40),(2,0),(2,40)],('INTEGER','USMALLINT'))
            values=[x for x in trace.seen if '/value/c/' in x[0] and x[-1] in (200,206)]
            assert len(values)==8,values
            diag=json.loads(c.execute('EXPLAIN (ANALYZE, FORMAT JSON) '+sql).fetchone()[1])
            scans=[n for n in query_nodes(diag['operator']) if n.get('type')=='TABLE_SCAN' and n.get('extra_info',{}).get('Function')=='READ_ZARR_EXPERIMENTAL']
            card=sorted(n['intermediate_rows'] for n in scans)
            assert card==[2,4,8],scans
            row['sql']=row['sql'].replace(str(server.server_port),'$PORT')
            print(json.dumps(dict(row,case='mixed_physical',chunk_requests=values,scan_rows=card)))
    finally:
        server.shutdown(); server.server_close(); thread.join()
    print(json.dumps({'status':'pass','mixed_exact':21,'bind_rejected':15,'physical_exact':5}))
if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='p4-modes-') as tmp:
        main(Path(sys.argv[1]).resolve(), Path(tmp))
